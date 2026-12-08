from __future__ import annotations

import contextlib
import io
import importlib.machinery
import importlib.util
import http.server
import json
import threading
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
SCRIPT = ROOT / "scripts" / "smoke-test"
loader = importlib.machinery.SourceFileLoader("argus_smoke", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
module = importlib.util.module_from_spec(spec)
loader.exec_module(module)


class LatestBackupArtifactSmokeTests(unittest.TestCase):
    def write_workload(self, root: Path, *, backup_allowed: bool) -> None:
        (root / "config").mkdir()
        (root / "config" / "workloads.json").write_text(
            json.dumps({"workloads": [{"id": "candidate"}]}),
            encoding="utf-8",
        )
        manifest = root / "workloads" / "candidate" / "manifest.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(
            json.dumps(
                {
                    "operations": {"backupAllowed": backup_allowed},
                    "backup": {
                        "backupAllowed": backup_allowed,
                        "destination": str(root / "backups" / "candidate"),
                    },
                }
            ),
            encoding="utf-8",
        )

    def test_no_active_backup_enabled_is_a_passing_no_op(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            root = Path(directory)
            self.write_workload(root, backup_allowed=False)
            smoke = module.Smoke()
            with contextlib.redirect_stdout(io.StringIO()):
                module.check_latest_backup_artifact(root, smoke, offline=False)
        self.assertEqual([], smoke.failures)

    def test_enabled_backup_still_requires_an_artifact(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            root = Path(directory)
            self.write_workload(root, backup_allowed=True)
            smoke = module.Smoke()
            with contextlib.redirect_stdout(io.StringIO()):
                module.check_latest_backup_artifact(root, smoke, offline=False)
        self.assertEqual(["candidate latest approved backup artifact exists"], smoke.failures)


class ActiveWorkloadEvidenceTests(unittest.TestCase):
    def build(self, root: Path, *, health: dict, backup: dict, route_url: str = "") -> None:
        (root / "config").mkdir()
        (root / "config" / "workloads.json").write_text(
            json.dumps({"workloads": [{"id": "w", "lifecycle": "active", "health": health}]}), encoding="utf-8"
        )
        routes = {"w": {"tailnet": {"enabled": bool(route_url), "url": route_url}}}
        (root / "config" / "routes.json").write_text(json.dumps({"workloadRoutes": routes}), encoding="utf-8")
        manifest = root / "workloads" / "w" / "manifest.json"
        manifest.parent.mkdir(parents=True)
        self.write_compose(root, "services:\n  a:\n    image: x\n")
        manifest.write_text(json.dumps({"backup": backup, "runtime": self.runtime}), encoding="utf-8")

    runtime = {"compose": {"path": "/srv/argus/workloads/w/source/compose.yml"}}

    def write_compose(self, root: Path, text: str) -> None:
        compose = root / "workloads" / "w" / "source" / "compose.yml"
        compose.parent.mkdir(parents=True, exist_ok=True)
        compose.write_text(text, encoding="utf-8")

    def run_check(self, root: Path, offline: bool = True) -> list[str]:
        smoke = module.Smoke()
        with contextlib.redirect_stdout(io.StringIO()):
            module.check_active_workload_evidence(root, smoke, offline)
        return smoke.failures

    def test_real_repo_active_workloads_have_health_and_pass(self) -> None:
        for workload_id, item in module.workload_map(ROOT).items():
            if item.get("lifecycle") == "active" or item["id"].startswith("nodens-"):
                self.assertTrue(item["health"]["enabled"], workload_id)
                self.assertTrue(item["health"]["url"].strip(), workload_id)
        self.assertEqual([], self.run_check(ROOT))

    def test_stateless_status_is_a_valid_backup_status(self) -> None:
        self.assertIn("stateless-by-design", module.BACKUP_STATUSES)
        schema = json.loads((ROOT / "config/schemas/workload-manifest.schema.json").read_text())
        self.assertIn("stateless-by-design", schema["properties"]["backup"]["properties"]["status"]["enum"])
        result = subprocess.run([sys.executable, str(ROOT / "scripts/validate-manifests")], capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stdout)

    def test_disabled_health_or_empty_url_fails(self) -> None:
        for health in ({"enabled": False, "url": "http://x/"}, {"enabled": True, "url": ""}):
            with tempfile.TemporaryDirectory(dir="/tmp") as directory:
                root = Path(directory)
                self.build(root, health=health, backup={"status": "stateless-by-design"})
                self.assertEqual(["w active or typed-deploy workload has health probe enabled with url"], self.run_check(root))

    def test_typed_deploy_workload_is_covered_without_active_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            root = Path(directory)
            self.build(root, health={"enabled": False, "url": ""}, backup={"status": "stateless-by-design"})
            (root / "config" / "workloads.json").write_text(
                json.dumps({"workloads": [{"id": "w", "lifecycle": "discovered", "health": {"enabled": False, "url": ""}}]}),
                encoding="utf-8",
            )
            (root / "workloads" / "w" / "manifest.json").write_text(
                json.dumps({"backup": {"status": "stateless-by-design"}, "runtime": self.runtime, "operations": {"deploy": {"allowed": True}}}),
                encoding="utf-8",
            )
            self.assertEqual(["w active or typed-deploy workload has health probe enabled with url"], self.run_check(root))

    def test_missing_backup_plan_fails(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            root = Path(directory)
            self.build(root, health={"enabled": True, "url": "http://x/"}, backup={})
            self.assertEqual(["w active or typed-deploy workload has backup plan"], self.run_check(root))

    def test_stateless_claim_with_volumes_or_bind_mounts_fails(self) -> None:
        for extra in ({"namedVolumes": ["data"]}, {"bindMounts": ["/srv/data"]}):
            with tempfile.TemporaryDirectory(dir="/tmp") as directory:
                root = Path(directory)
                self.build(root, health={"enabled": True, "url": "http://x/"}, backup={"status": "stateless-by-design", **extra})
                self.assertEqual(["w stateless workload has no volumes or bind mounts"], self.run_check(root))

    def test_planned_or_disabled_backup_does_not_count_as_a_plan(self) -> None:
        for status in ("planned", "disabled", "needs-discovery", "blocked"):
            with tempfile.TemporaryDirectory(dir="/tmp") as directory:
                root = Path(directory)
                self.build(root, health={"enabled": True, "url": "http://x/"}, backup={"status": status})
                manifest = root / "workloads" / "w" / "manifest.json"
                manifest.write_text(
                    json.dumps({"backup": {"status": status}, "runtime": self.runtime, "operations": {"deploy": {"allowed": True}}}),
                    encoding="utf-8",
                )
                self.assertEqual(["w active or typed-deploy workload has backup plan"], self.run_check(root))

    def test_stateless_claim_is_checked_against_the_compose_file(self) -> None:
        stateless = {"status": "stateless-by-design", "namedVolumes": [], "bindMounts": []}
        bad = (
            "services:\n  a:\n    volumes:\n      - type: bind\n        source: /srv/data\n        target: /d\n",
            "services:\n  a:\n    volumes:\n      - data:/d\nvolumes:\n  data:\n",
            "services:\n  a:\n    volumes:\n      - /var/lib/argus/other/x:/d\n",
        )
        for compose in bad:
            with tempfile.TemporaryDirectory(dir="/tmp") as directory:
                root = Path(directory)
                self.build(root, health={"enabled": True, "url": "http://x/"}, backup=stateless)
                self.write_compose(root, compose)
                self.assertEqual(["w stateless workload has no volumes or bind mounts"], self.run_check(root), compose)
        ingress = "services:\n  a:\n    volumes:\n      - type: bind\n        source: /var/lib/argus/sandbox-ingress/w\n        target: /run/x\nnetworks:\n  n: {}\n"
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            root = Path(directory)
            self.build(root, health={"enabled": True, "url": "http://x/"}, backup=stateless)
            self.write_compose(root, ingress)
            self.assertEqual([], self.run_check(root))

    def test_live_health_and_route_must_return_expected_status(self) -> None:
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200 if self.path == "/" else 503)
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            root = Path(directory)
            self.build(root, health={"enabled": True, "url": base + "/", "timeoutSeconds": 2}, backup={"status": "stateless-by-design"}, route_url=base + "/")
            self.assertEqual([], self.run_check(root, offline=False))
            self.build_route_down(root, base)
            self.assertEqual(["w route returns 200"], self.run_check(root, offline=False))
            self.build_route_down(root, base, probe_path="/")
            self.assertEqual([], self.run_check(root, offline=False))
            self.build_route_down(root, base, probe_path="//evil")
            self.assertEqual(["w route probePath is an absolute path"], self.run_check(root, offline=False))

    def build_route_down(self, root: Path, base: str, probe_path: str = "") -> None:
        tailnet = {"enabled": True, "url": base + "/down"}
        if probe_path:
            tailnet = {"enabled": True, "url": base, "probePath": probe_path}
        routes = {"w": {"tailnet": tailnet}}
        (root / "config" / "routes.json").write_text(json.dumps({"workloadRoutes": routes}), encoding="utf-8")


class OperatorLinkReleaseTests(unittest.TestCase):
    def check(self, *, cut_over: bool, link_into_release: bool) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            base = Path(tmp).resolve()
            repo, release_tree = base / "srv", base / "releases" / ("a" * 40)
            for tree in (repo, release_tree):
                (tree / "scripts").mkdir(parents=True)
                for name in module.APPROVED_OPERATOR_LINKS.values():
                    (tree / "scripts" / name).write_text("#!/bin/sh\n")
                    (tree / "scripts" / name).chmod(0o755)
            current = base / "current"
            if cut_over:
                current.symlink_to(release_tree)
            bin_dir = base / "bin"
            bin_dir.mkdir()
            for link, target in module.APPROVED_OPERATOR_LINKS.items():
                (bin_dir / link).symlink_to((current if link_into_release else repo) / "scripts" / target)
            smoke = module.Smoke()
            module.check_operator_links(repo, smoke, False, release=current, bin_dir=bin_dir)
            return smoke.failures

    def test_before_cutover_links_point_into_the_checkout(self) -> None:
        self.assertEqual([], self.check(cut_over=False, link_into_release=False))

    def test_after_cutover_links_must_point_into_the_release(self) -> None:
        self.assertEqual([], self.check(cut_over=True, link_into_release=True))
        self.assertIn("argus operator link target valid", self.check(cut_over=True, link_into_release=False))


class ScriptsUnderTestTests(unittest.TestCase):
    def test_checks_run_scripts_shipped_with_the_smoke_test_not_the_inspected_checkout(self) -> None:
        self.assertEqual(SCRIPT.resolve().parent, module.SCRIPTS)
        calls: list[list[str]] = []

        def fake_run(command, cwd, env=None):
            calls.append(command)
            return SimpleNamespace(returncode=0, stdout='{"ok": true}', stderr="")

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            checkout = Path(tmp)
            with mock.patch.object(module, "run", side_effect=fake_run):
                module.check_p6_evidence(checkout, module.Smoke())
        self.assertEqual([[str(module.SCRIPTS / "argus-template-check"), "--json"]], calls)


class DoctorAuditSmokeTests(unittest.TestCase):
    def run_doctor(self, *, returncode: int, stdout: str) -> tuple[module.Smoke, list[str]]:
        smoke = module.Smoke()
        output = io.StringIO()
        fake = SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")
        with mock.patch.object(module, "run", return_value=fake), contextlib.redirect_stdout(output):
            module.check_doctor(ROOT, smoke, offline=True)
        return smoke, output.getvalue().splitlines()

    def test_failing_rows_print_one_doctor_line_each_before_one_failure(self) -> None:
        payload = {
            "ok": False,
            "failures": 2,
            "checks": [
                {"ok": False, "message": "alpha check"},
                {"ok": True, "message": "passing check"},
                {"ok": False, "message": "beta check"},
            ],
        }
        smoke, lines = self.run_doctor(returncode=1, stdout=json.dumps(payload))
        self.assertEqual(
            [
                "DOCTOR fail alpha check",
                "DOCTOR fail beta check",
                "FAIL doctor security audit clean: 2 failing: alpha check",
            ],
            lines,
        )
        self.assertEqual(["doctor security audit clean: 2 failing: alpha check"], smoke.failures)

    def test_clean_payload_prints_pass_and_no_doctor_line(self) -> None:
        payload = {
            "ok": True,
            "failures": 0,
            "checks": [
                {"ok": True, "message": "ok check"},
                {"ok": True, "warn": True, "message": "warn check"},
            ],
        }
        smoke, lines = self.run_doctor(returncode=0, stdout=json.dumps(payload))
        self.assertEqual([], smoke.failures)
        self.assertEqual(["PASS doctor security audit clean"], lines)

    def test_invalid_doctor_json_keeps_the_json_failure(self) -> None:
        smoke, lines = self.run_doctor(returncode=1, stdout="not json")
        self.assertEqual(["doctor JSON valid"], smoke.failures)
        self.assertFalse([line for line in lines if line.startswith("DOCTOR")])

    def test_non_object_json_fails_plainly_without_raising(self) -> None:
        for stdout in ("[]", "null", '"x"', "3"):
            with self.subTest(stdout=stdout):
                smoke, lines = self.run_doctor(returncode=1, stdout=stdout)
                self.assertEqual(["doctor security audit clean"], smoke.failures)
                self.assertFalse([line for line in lines if line.startswith("DOCTOR")])

    def test_non_zero_exit_without_failing_rows_fails_plainly(self) -> None:
        payloads = (
            {"ok": False},
            {"ok": False, "checks": "x"},
            {"ok": False, "checks": [1, {"ok": True, "message": "m"}]},
            {"ok": False, "checks": [{"ok": True, "message": "m"}]},
        )
        for payload in payloads:
            with self.subTest(payload=payload):
                smoke, lines = self.run_doctor(returncode=1, stdout=json.dumps(payload))
                self.assertEqual(["doctor security audit clean"], smoke.failures)
                self.assertFalse([line for line in lines if line.startswith("DOCTOR")])

    def test_row_messages_stay_single_line_and_are_all_counted(self) -> None:
        payload = {
            "ok": False,
            "checks": [
                {"ok": False},
                {"ok": False, "message": ""},
                {"ok": False, "message": None},
                {"ok": False, "message": "line one\nFAIL x\nSmoke summary: 0 failure(s), 0 warning(s)"},
                {"ok": False, "message": "tab\tand\r\nreturn"},
            ],
        }
        smoke, lines = self.run_doctor(returncode=1, stdout=json.dumps(payload))
        self.assertEqual(
            [
                "DOCTOR fail unnamed check",
                "DOCTOR fail unnamed check",
                "DOCTOR fail unnamed check",
                "DOCTOR fail line one FAIL x Smoke summary: 0 failure(s), 0 warning(s)",
                "DOCTOR fail tab and return",
                "FAIL doctor security audit clean: 5 failing: unnamed check",
            ],
            lines,
        )
        self.assertEqual(["doctor security audit clean: 5 failing: unnamed check"], smoke.failures)

    def test_unicode_line_separators_in_messages_collapse_to_one_line(self) -> None:
        message = "a b c\x85d\x0be\x0cf\x1cg"
        payload = {"ok": False, "checks": [{"ok": False, "message": message}]}
        smoke, lines = self.run_doctor(returncode=1, stdout=json.dumps(payload))
        self.assertEqual(
            ["DOCTOR fail a b c d e f g", "FAIL doctor security audit clean: 1 failing: a b c d e f g"], lines
        )
        self.assertEqual(["doctor security audit clean: 1 failing: a b c d e f g"], smoke.failures)

    def test_lone_surrogate_in_message_does_not_crash_a_strict_utf8_stdout(self) -> None:
        payload = '{"ok": false, "checks": [{"ok": false, "message": "bad \\ud800 name"}]}'
        smoke = module.Smoke()
        raw = io.BytesIO()
        strict = io.TextIOWrapper(raw, encoding="utf-8", errors="strict", newline="\n")
        fake = SimpleNamespace(returncode=1, stdout=payload, stderr="")
        with mock.patch.object(module, "run", return_value=fake), contextlib.redirect_stdout(strict):
            module.check_doctor(ROOT, smoke, offline=True)
        strict.flush()
        lines = raw.getvalue().decode("utf-8").splitlines()
        self.assertEqual(2, len(lines))
        self.assertTrue(lines[0].startswith("DOCTOR fail bad "))
        self.assertTrue(lines[0].endswith(" name"))
        self.assertEqual(1, len(smoke.failures))

    def test_decision_uses_exit_status_and_ok_flag_together(self) -> None:
        cases = (
            ("exit 0 with ok false lists failing row", 0, {"ok": False, "checks": [{"ok": False, "message": "bad check"}]}),
            ("exit 1 with ok true lists failing row", 1, {"ok": True, "checks": [{"ok": False, "message": "bad check"}]}),
        )
        for label, returncode, payload in cases:
            with self.subTest(label):
                smoke, lines = self.run_doctor(returncode=returncode, stdout=json.dumps(payload))
                self.assertEqual(["DOCTOR fail bad check", "FAIL doctor security audit clean: 1 failing: bad check"], lines)
                self.assertEqual(["doctor security audit clean: 1 failing: bad check"], smoke.failures)
        smoke, lines = self.run_doctor(
            returncode=0, stdout=json.dumps({"ok": True, "checks": [{"ok": False, "message": "bad check"}]})
        )
        self.assertEqual(["PASS doctor security audit clean"], lines)
        self.assertEqual([], smoke.failures)


if __name__ == "__main__":
    unittest.main()
