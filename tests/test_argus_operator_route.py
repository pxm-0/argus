"""D034/D035: one hostname, one socket, never a workload's public route; enabled only when the dashboard state stays hidden."""

from __future__ import annotations

import io
import json
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import argus_cloudflare_allowlist as allowlist  # noqa: E402

HOST = allowlist.OPERATOR_HOSTNAME
SERVICE = allowlist.OPERATOR_SERVICE
BLOCKED = {"status": 302, "accessBlocked": True}
OPEN = {"status": 200, "accessBlocked": False}
HIDDEN = {"status": 404, "accessBlocked": False}
PREVIOUS = (
    "tunnel: t\ncredentials-file: /etc/cloudflared/t.json\ningress:\n"
    '  - hostname: "nodens.dev"\n    service: "unix:/n.sock"\n  - service: http_status:404\n'
)


def shipped() -> dict:
    return json.loads((ROOT / "config" / "exposure.json").read_text())


def with_provider(**changes: object) -> dict:
    exposure = shipped()
    exposure["providers"]["cloudflare"] = {**exposure["providers"]["cloudflare"], **changes}
    return exposure


def ingress(hostname: str, service: str, extra: str = "") -> str:
    return f'ingress:\n  - hostname: "{hostname}"\n    service: "{service}"\n{extra}  - service: http_status:404\n'


class IngressTests(unittest.TestCase):
    def test_the_operator_hostname_is_accepted_only_with_its_own_socket(self) -> None:
        self.assertEqual([], allowlist.ingress_problems(ingress(HOST, SERVICE), shipped()))
        # doctor passes a workload map; the operator rule belongs to no workload.
        self.assertEqual([], allowlist.ingress_problems(ingress(HOST, SERVICE), shipped(), {}))
        for text in (
            ingress(HOST, "http://127.0.0.1:8088"),
            ingress(HOST, SERVICE, '    path: "/api"\n'),
            ingress("nodens.dev", SERVICE),
        ):
            with self.subTest(text=text):
                self.assertTrue(allowlist.ingress_problems(text, shipped()))

    def test_without_the_declared_route_the_hostname_is_refused(self) -> None:
        for declared in (None, {}, {"hostname": "other.nodens.dev"}, {"hostname": HOST, "service": "x"}):
            with self.subTest(declared=declared):
                self.assertTrue(allowlist.ingress_problems(ingress(HOST, SERVICE), with_provider(operatorRoute=declared)))

    def test_the_operator_hostname_can_never_be_allowlisted_for_public(self) -> None:
        exposure = with_provider(publicAllowlist=[{"workloadId": "x", "hostnames": [HOST]}])
        with self.assertRaises(allowlist.AllowlistError):
            allowlist.public_allowlist(exposure)

    def test_the_listener_and_the_route_name_the_same_socket(self) -> None:
        plan = (ROOT / "scripts" / "argus-caddy-dashboard-plan").read_text()
        self.assertIn(SERVICE.replace("unix:", "bind unix/") + "|0660", plan)


class CommandTests(unittest.TestCase):
    def run_command(self, action: str, *, probe: dict = BLOCKED, leak: dict = HIDDEN, confirmed: bool = True, socket: bool = True,
                    previous: str = PREVIOUS, exposure: dict | None = None) -> tuple[int, str, str]:
        namespace = runpy.run_path(str(ROOT / "scripts" / "argus-cloudflare-activate"))
        globals_ = namespace["main"].__globals__
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "cloudflared.yml"
            config_path.write_text(previous)
            declared = exposure or shipped()
            declared["providers"]["cloudflare"]["activationConfigPath"] = str(config_path)

            def install(path: Path, text: str) -> dict:
                path.write_text(text)
                return {"ok": True}

            replacements = {
                "load_json": lambda name: declared,
                "install_config": install,
                "reload_cloudflared": lambda: {"ok": True},
                "stop_cloudflared": lambda: {"ok": True},
                "external_probe": lambda url: probe if url == f"https://{HOST}" else leak,
                "operator_confirms_status_page": confirmed if callable(confirmed) else lambda hostname: confirmed,
                "socket_ready": lambda: socket,
                "audit": lambda *args, **kwargs: None,
                "sleep": lambda seconds: None,
            }
            argv = ["argus-cloudflare-activate", "operator-route", action]
            with patch.dict(globals_, replacements), patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()) as out:
                code = globals_["main"]()
            return code, config_path.read_text(), out.getvalue()

    def test_enable_adds_the_rule_and_keeps_the_public_ones(self) -> None:
        code, final, _ = self.run_command("enable")
        self.assertEqual(0, code)
        self.assertIn(HOST, final)
        self.assertIn(SERVICE, final)
        self.assertIn('hostname: "nodens.dev"', final)

    def test_enable_accepts_the_page_with_or_without_access_in_front(self) -> None:
        for probe in (OPEN, BLOCKED):
            with self.subTest(probe=probe):
                code, final, _ = self.run_command("enable", probe=probe)
                self.assertEqual(0, code)
                self.assertIn(HOST, final)

    def test_enable_is_undone_when_the_state_leaks_the_page_is_down_or_the_operator_does_not_confirm(self) -> None:
        failing = (
            {"leak": OPEN},
            {"probe": {"status": 502, "accessBlocked": False}},
            {"probe": OPEN, "leak": {"status": "fail", "accessBlocked": False}},
            {"probe": OPEN, "leak": {"status": 500, "accessBlocked": False}},
            {"confirmed": False},
        )
        for options in failing:
            with self.subTest(options=options):
                code, final, _ = self.run_command("enable", **options)
                self.assertEqual(2, code)
                self.assertNotIn(HOST, final)
                self.assertIn('hostname: "nodens.dev"', final)

    def test_a_failed_re_enable_removes_the_rule_that_was_already_live(self) -> None:
        enabled = self.run_command("enable")[1]
        code, final, _ = self.run_command("enable", previous=enabled, leak=OPEN)
        self.assertEqual(2, code)
        self.assertNotIn(HOST, final)

    def test_an_interrupted_enable_removes_the_rule(self) -> None:
        def interrupt(hostname: str) -> bool:
            raise KeyboardInterrupt

        code, final, _ = self.run_command("enable", confirmed=interrupt)
        self.assertEqual(2, code)
        self.assertNotIn(HOST, final)

    def test_enable_refuses_before_touching_anything(self) -> None:
        for options in ({"socket": False}, {"exposure": with_provider(operatorRoute=None)}, {"exposure": with_provider(enabled=False)}):
            with self.subTest(options=list(options)):
                code, final, _ = self.run_command("enable", **options)
                self.assertEqual((2, PREVIOUS), (code, final))

    def test_disable_removes_only_the_operator_rule_even_if_the_route_was_undeclared(self) -> None:
        enabled = self.run_command("enable")[1]
        code, final, _ = self.run_command("disable", previous=enabled, exposure=with_provider(operatorRoute=None))
        self.assertEqual(0, code)
        self.assertNotIn(HOST, final)
        self.assertIn("nodens.dev", final)


if __name__ == "__main__":
    unittest.main()
