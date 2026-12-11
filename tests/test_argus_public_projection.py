"""D035: the public showcase copies named fields only, and the scanner refuses private detail."""

from __future__ import annotations

import base64
import copy
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import argus_public_projection as showcase  # noqa: E402

NOW = 1_800_000_000.0
ALLOWLIST = {"site-production": {"example.org", "www.example.org"}, "archive-public": {"archive.example.org"}}
CONFIG = {
    "schemaVersion": 1,
    "title": "Argus",
    "tagline": "A private-first control plane.",
    "summary": "Runs a small fleet of services.",
    "highlights": ["Every change is reviewed."],
    "services": [
        {"workloadId": "site-production", "name": "example.org", "summary": "Site.", "link": "https://example.org/"},
        {"workloadId": "archive-public", "name": "Archive", "summary": "Releases.", "link": "https://archive.example.org/"},
    ],
}
LINKS = {"https://example.org/", "https://archive.example.org/"}
FORBIDDEN = {"site-production", "archive-public", "secret-editor", "personal-managed"}


def stamp(offset: float = 0) -> str:
    return datetime.fromtimestamp(NOW + offset, timezone.utc).isoformat().replace("+00:00", "Z")


def alerts(*rows: dict, offset: float = -60) -> dict:
    return {"generatedAt": stamp(offset), "alerts": list(rows)}


class ConfigTests(unittest.TestCase):
    def test_the_repository_config_is_valid_and_its_page_passes_the_scanner(self) -> None:
        exposure = json.loads((ROOT / "config" / "exposure.json").read_text())
        config = showcase.validate_config(json.loads((ROOT / "config" / "argus" / "public-showcase.json").read_text()), showcase.public_hostnames(exposure))
        for state in (None, alerts()):
            files = showcase.build_files(showcase.project(config, state, NOW))
            showcase.scan(files, {item["link"] for item in config["services"]}, showcase.forbidden_identifiers(ROOT))

    def test_bad_configs_are_refused(self) -> None:
        def changed(path: list, value: object) -> dict:
            config = copy.deepcopy(CONFIG)
            target = config
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            return config

        cases = {
            "extra key": {**CONFIG, "notes": "x"},
            "schema": changed(["schemaVersion"], 2),
            "untrimmed": changed(["title"], " Argus"),
            "too long": changed(["summary"], "x" * 281),
            "no highlights": changed(["highlights"], []),
            "private workload": changed(["services", 0, "workloadId"], "secret-editor"),
            "duplicate": changed(["services", 1], CONFIG["services"][0]),
            "extra service key": changed(["services", 0, "port"], 80),
            "http link": changed(["services", 0, "link"], "http://example.org/"),
            "other host": changed(["services", 0, "link"], "https://archive.example.org/"),
            "path": changed(["services", 0, "link"], "https://example.org/admin"),
            "port": changed(["services", 0, "link"], "https://example.org:8443/"),
            "userinfo": changed(["services", 0, "link"], "https://a@example.org/"),
            "upper case": changed(["services", 0, "link"], "https://Example.org/"),
            "query": changed(["services", 0, "link"], "https://example.org/?x=1"),
        }
        for name, config in cases.items():
            with self.subTest(name), self.assertRaises(showcase.ShowcaseError):
                showcase.validate_config(config, ALLOWLIST)


class StatusTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = showcase.validate_config(CONFIG, ALLOWLIST)

    def statuses(self, state: object) -> tuple[str, list[str]]:
        document = showcase.project(self.config, state, NOW)
        return document["overall"], [item["status"] for item in document["services"]]

    def test_health_alerts_map_to_three_coarse_states(self) -> None:
        self.assertEqual(("operational", ["operational", "operational"]), self.statuses(alerts()))
        warn = {"id": "health:site-production", "severity": "warn"}
        page = {"id": "health:archive-public", "severity": "page"}
        self.assertEqual(("degraded", ["degraded", "operational"]), self.statuses(alerts(warn)))
        self.assertEqual(("down", ["degraded", "down"]), self.statuses(alerts(warn, page)))

    def test_host_alerts_do_not_reach_the_page(self) -> None:
        host = {"id": "storage-usage:/", "severity": "page", "detail": "/ 95% full"}
        self.assertEqual(("operational", ["operational", "operational"]), self.statuses(alerts(host)))

    def test_missing_stale_or_future_alert_state_is_unknown(self) -> None:
        for state in (None, {}, {"generatedAt": "nonsense", "alerts": []}, alerts(offset=-showcase.STALE_SECONDS - 1), alerts(offset=3600)):
            with self.subTest(state=state):
                self.assertEqual(("unknown", ["unknown", "unknown"]), self.statuses(state))

    def test_the_document_carries_no_workload_ids_and_a_rounded_time(self) -> None:
        document = showcase.project(self.config, alerts(), NOW)
        self.assertNotIn("workloadId", json.dumps(document))
        self.assertTrue(document["updated"].endswith(":00 UTC") or document["updated"][-6:-4] in {"15", "30", "45"})


class ScannerTests(unittest.TestCase):
    def setUp(self) -> None:
        config = showcase.validate_config(CONFIG, ALLOWLIST)
        self.files = showcase.build_files(showcase.project(config, alerts(), NOW))

    def refused(self, leak: str) -> None:
        files = dict(self.files)
        files["index.html"] = files["index.html"].replace(b"</main>", f"<p>{leak}</p></main>".encode())
        with self.assertRaises(showcase.ShowcaseError):
            showcase.scan(files, LINKS, FORBIDDEN)

    def test_a_clean_artifact_passes(self) -> None:
        showcase.scan(self.files, LINKS, FORBIDDEN)

    def test_each_forbidden_category_is_refused_raw(self) -> None:
        for leak in (
            "192.168.1.20", "100.101.102.103", "fd7a:115c:a1e0::1", "box.tail1234.ts.net", "nas.local",
            "example.org:8443", "/srv/argus/runtime/", "/api/dashboard-state", "https://evil.example.com",
            "site-production", "personal-managed", "session expired", "backup settings", "audit trail",
            "ghp_abcdefghijklmnop", "tailscale", "oreochiserver", "fetch(x)",
        ):
            with self.subTest(leak=leak):
                self.refused(leak)

    def test_forbidden_values_are_refused_when_encoded(self) -> None:
        for leak in ("192.168.1.20", "/srv/argus/runtime/", "site-production"):
            for encoded in (
                urllib.parse.quote(leak, safe=""),
                "".join(f"&#{ord(char)};" for char in leak),
                base64.b64encode(f"value {leak} value".encode()).decode(),
            ):
                with self.subTest(encoded=encoded):
                    self.refused(encoded)

    def test_unexpected_files_are_refused(self) -> None:
        with self.assertRaises(showcase.ShowcaseError):
            showcase.scan({**self.files, "app.js": b""}, LINKS, FORBIDDEN)


class PublishTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name) / "public-view"
        config = showcase.validate_config(CONFIG, ALLOWLIST)
        self.files = showcase.build_files(showcase.project(config, alerts(), NOW))

    def test_publish_writes_a_verified_directory_and_switches_current(self) -> None:
        target = showcase.publish(self.files, self.output)
        current = self.output / "current"
        self.assertTrue(current.is_symlink())
        self.assertEqual(target.resolve(), current.resolve())
        self.assertEqual(sorted([*showcase.ARTIFACT_FILES, "checksums.sha256"]), sorted(path.name for path in target.iterdir()))
        self.assertEqual(target, showcase.publish(self.files, self.output))

    def test_a_tampered_artifact_is_not_switched_to(self) -> None:
        target = showcase.publish(self.files, self.output)
        (target / "index.html").write_text("defaced")
        with self.assertRaises(showcase.ShowcaseError):
            showcase.publish(self.files, self.output)

    def test_old_artifacts_are_pruned(self) -> None:
        for number in range(showcase.KEEP_ARTIFACTS + 3):
            files = {**self.files, "style.css": f"/* {number} */".encode()}
            target = showcase.publish(files, self.output)
            os.utime(target, (NOW + number, NOW + number))
        kept = [path for path in self.output.iterdir() if path.is_dir() and not path.is_symlink()]
        self.assertEqual(showcase.KEEP_ARTIFACTS, len(kept))
        self.assertTrue((self.output / "current").resolve().is_dir())

    def test_a_refused_build_keeps_the_current_artifact(self) -> None:
        root = Path(self.directory.name) / "root"
        for name in ("config/argus", "runtime/alerts"):
            (root / name).mkdir(parents=True)
        exposure = {"providers": {"cloudflare": {"publicAllowlist": [{"workloadId": key, "hostnames": sorted(value)} for key, value in ALLOWLIST.items()]}}}
        (root / "config" / "exposure.json").write_text(json.dumps(exposure))
        (root / "config" / "workloads.json").write_text(json.dumps({"workloads": [{"id": item} for item in sorted(FORBIDDEN)]}))
        (root / "config" / "argus" / "domains.json").write_text(json.dumps({"domains": []}))
        leaky = copy.deepcopy(CONFIG)
        leaky["highlights"] = ["Runs on 192.168.1.20."]
        (root / "config" / "argus" / "public-showcase.json").write_text(json.dumps(leaky))
        before = showcase.publish(self.files, self.output)
        previous = os.environ.get("ARGUS_ROOT")
        os.environ["ARGUS_ROOT"] = str(root)
        try:
            with open(os.devnull, "w") as sink, unittest.mock.patch("sys.stderr", sink):
                code = showcase.main(["--output-root", str(self.output)])
        finally:
            if previous is None:
                os.environ.pop("ARGUS_ROOT")
            else:
                os.environ["ARGUS_ROOT"] = previous
        self.assertEqual(2, code)
        self.assertEqual(before.resolve(), (self.output / "current").resolve())


if __name__ == "__main__":
    unittest.main()
