"""D036: one hostname, one socket, never a workload route; enabled only while Cloudflare Access refuses every path."""

from __future__ import annotations

import io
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
from tests.test_argus_operator_listener import ROUTES, load_plan  # noqa: E402
from tests.test_argus_operator_route import BLOCKED, OPEN, PREVIOUS, ingress, shipped, with_provider  # noqa: E402

HOST = allowlist.CONTROL_HOSTNAME
SERVICE = allowlist.CONTROL_SERVICE


class ControlIngressTests(unittest.TestCase):
    def test_the_control_hostname_is_accepted_only_with_its_own_socket(self) -> None:
        self.assertEqual([], allowlist.ingress_problems(ingress(HOST, SERVICE), shipped()))
        self.assertEqual([], allowlist.ingress_problems(ingress(HOST, SERVICE), shipped(), {}))
        for text in (
            ingress(HOST, allowlist.OPERATOR_SERVICE),
            ingress(HOST, "http://127.0.0.1:8088"),
            ingress(HOST, SERVICE, '    path: "/api"\n'),
            ingress("nodens.dev", SERVICE),
            ingress(allowlist.OPERATOR_HOSTNAME, SERVICE),
        ):
            with self.subTest(text=text):
                self.assertTrue(allowlist.ingress_problems(text, shipped()))

    def test_without_the_declared_route_the_hostname_is_refused(self) -> None:
        for declared in (None, {}, {"hostname": "other.nodens.dev"}, {"hostname": HOST, "service": "x"}):
            with self.subTest(declared=declared):
                self.assertTrue(allowlist.ingress_problems(ingress(HOST, SERVICE), with_provider(controlRoute=declared)))

    def test_the_control_hostname_can_never_be_a_workload_route(self) -> None:
        with self.assertRaises(allowlist.AllowlistError):
            allowlist.public_allowlist(with_provider(publicAllowlist=[{"workloadId": "x", "hostnames": [HOST]}]))

    def test_the_listener_and_the_route_name_the_same_socket(self) -> None:
        plan = (ROOT / "scripts" / "argus-caddy-dashboard-plan").read_text()
        self.assertIn(SERVICE.replace("unix:", "bind unix/") + "|0660", plan)


class ControlCommandTests(unittest.TestCase):
    def run_command(self, action: str, *, probe: dict = BLOCKED, leak: dict = BLOCKED, confirmed: bool = True,
                    socket: bool = True, previous: str = PREVIOUS, exposure: dict | None = None) -> tuple[int, str]:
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
                "operator_confirms_locked_dashboard": lambda hostname: confirmed,
                "control_socket_ready": lambda: socket,
                "audit": lambda *args, **kwargs: None,
                "sleep": lambda seconds: None,
            }
            argv = ["argus-cloudflare-activate", "control-route", action]
            with patch.dict(globals_, replacements), patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
                code = globals_["main"]()
            return code, config_path.read_text()

    def test_enable_adds_the_rule_only_while_access_refuses_everything(self) -> None:
        code, final = self.run_command("enable")
        self.assertEqual(0, code)
        self.assertIn(HOST, final)
        self.assertIn(SERVICE, final)
        self.assertIn('hostname: "nodens.dev"', final)

    def test_enable_is_undone_when_anything_answers_without_access_or_the_operator_does_not_confirm(self) -> None:
        for options in (
            {"probe": OPEN},
            {"leak": OPEN},
            {"leak": {"status": 404, "accessBlocked": False}},
            {"probe": {"status": 502, "accessBlocked": False}},
            {"confirmed": False},
        ):
            with self.subTest(options=options):
                code, final = self.run_command("enable", **options)
                self.assertEqual(2, code)
                self.assertNotIn(HOST, final)
                self.assertIn('hostname: "nodens.dev"', final)

    def test_enable_refuses_before_touching_anything(self) -> None:
        for options in ({"socket": False}, {"exposure": with_provider(controlRoute=None)}, {"exposure": with_provider(enabled=False)}):
            with self.subTest(options=list(options)):
                self.assertEqual((2, PREVIOUS), self.run_command("enable", **options))

    def test_disable_removes_only_the_control_rule(self) -> None:
        enabled = self.run_command("enable")[1]
        code, final = self.run_command("disable", previous=enabled, exposure=with_provider(controlRoute=None))
        self.assertEqual(0, code)
        self.assertNotIn(HOST, final)
        self.assertIn("nodens.dev", final)


class ControlListenerTests(unittest.TestCase):
    def test_the_listener_is_exactly_the_reviewed_one(self) -> None:
        # Exact on purpose: identity may come only from the API's verified Access answer.
        caddy = load_plan().render_control(ROUTES)
        directives = [line.strip() for line in caddy.splitlines() if line.strip() and not line.strip().startswith("#")]
        self.assertEqual(
            [
                "http://arguscontrol.nodens.dev {",
                "bind unix//var/lib/argus/operator-ingress/control.sock|0660",
                "root * /srv/argus/control-plane/dashboard/public",
                "header {",
                "Cache-Control no-store",
                "Content-Security-Policy \"frame-ancestors 'none'\"",
                "X-Content-Type-Options nosniff",
                "Referrer-Policy no-referrer",
                "}",
                "route {",
                "vars {",
                "argus_csrf {http.request.header.X-Argus-CSRF}",
                "argus_csrf_bootstrap {http.request.header.X-Argus-CSRF-Bootstrap}",
                "}",
                "request_header -X-Argus-*",
                "request_header -Tailscale-*",
                "forward_auth 127.0.0.1:8099 {",
                "uri /api/access/identity",
                "copy_headers X-Argus-Access-Login",
                "}",
                "request_header X-Argus-Tailnet-Login {http.request.header.X-Argus-Access-Login}",
                "request_header -X-Argus-Access-Login",
                "request_header -Cf-Access-Jwt-Assertion",
                "request_header X-Argus-CSRF {vars.argus_csrf}",
                "request_header X-Argus-CSRF-Bootstrap {vars.argus_csrf_bootstrap}",
                "request_header X-Argus-Proxy-Token {$ARGUS_OPERATOR_PROXY_TOKEN}",
                "reverse_proxy /api/* 127.0.0.1:8099",
                "file_server",
                "}",
                "}",
            ],
            directives,
        )

    def test_client_identity_is_dropped_before_the_access_check_sets_it(self) -> None:
        caddy = load_plan().render_control(ROUTES)
        self.assertLess(caddy.index("request_header -X-Argus-*"), caddy.index("forward_auth"))
        self.assertLess(caddy.index("forward_auth"), caddy.index("request_header X-Argus-Tailnet-Login"))
        self.assertNotIn("Tailscale-User-Login", caddy)


if __name__ == "__main__":
    unittest.main()
