"""D035: the public dashboard gets a field-by-field sanitised state, and the scanner refuses private detail."""

from __future__ import annotations

import base64
import json
import os
import socket
import sys
import tempfile
import unittest
import unittest.mock
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import argus_public_projection as public  # noqa: E402

NOW = 1_800_000_000.0
PUBLIC_HOSTS = {"example.org"}
PRIVATE_URL = "https://box.tail1234.ts.net:8445"


def stamp(offset: float = 0) -> str:
    return datetime.fromtimestamp(NOW + offset, timezone.utc).isoformat().replace("+00:00", "Z")


def private_state() -> dict:
    """A dashboard state shaped like the real one, full of private values."""
    workload = {
        "id": "site-production",
        "name": "Site",
        "description": "Personal site.",
        "kind": "web-app",
        "lifecycle": "active",
        "paths": {"root": "/srv/argus/workloads/site", "legacy": "/home/oreo/site"},
        "runtime": {"composePath": "/srv/argus/workloads/site/compose.yml", "imagePin": "sha256:abc"},
        "network": {"internalPort": 3000, "localUrl": "http://127.0.0.1:3000", "observedBindings": ["127.0.0.1:3000->3000/tcp"]},
        "health": {"enabled": True, "url": PRIVATE_URL + "/healthz"},
        "access": {"desired": "tailnet", "effective": "tailnet", "urls": {"tailnet": PRIVATE_URL}, "lastError": "dial 10.0.0.4"},
        "privacy": {"privacy": "sensitive", "reason": "mounts /home/oreo/.ssh", "updatedBy": "owner@example.invalid"},
        "routes": {"cloudflare": {"enabled": True, "mode": "public", "hostname": "example.org"}, "tailnet": {"enabled": True, "url": PRIVATE_URL}},
        "backup": {"status": "ok", "destination": "/srv/argus/runtime/backups/site", "namedVolumes": ["vol_secret"]},
        "migration": {"status": "migrated", "originalPath": "/home/oreo/site"},
        "manifest": {"canonicalRoot": "/srv/argus/workloads/site"},
        "operations": {"restart": {"enabled": True}},
        "actions": {"restart": True},
        "lastAuditEvent": {"timestamp": stamp(-600), "action": "restart", "result": "succeeded", "actor": "owner@example.invalid"},
    }
    leaky = {**workload, "id": "editor", "name": "Editor on 192.168.1.20", "description": "see /srv/editor/notes",
             "routes": {"cloudflare": {"enabled": True, "mode": "public", "hostname": "evil.example.com"}}}
    return {
        "generatedAt": stamp(),
        "workloads": [workload, leaky],
        "privacyStates": ["sensitive"],
        "accessStates": ["tailnet"],
        "routes": {"dashboard": {"url": PRIVATE_URL}, "api": {"bind": "127.0.0.1", "port": 8099}, "observed": {"tailscaleIp": "100.75.1.2"}},
        "exposure": {"defaultProvider": "tailscale", "providers": {
            "cloudflare": {"enabled": True, "configPath": "/srv/argus/cloudflare/x.yml", "publicAllowlist": [{"workloadId": "site-production", "hostnames": ["example.org"]}]},
            "tailscale": {"enabled": True, "funnel": {"observedEnabled": False, "observedUrl": ""}},
        }},
        "monitoring": {"historyPath": "/srv/argus/runtime/metrics.jsonl", "refreshSeconds": 3},
        "events": [{"timestamp": stamp(-60), "workloadId": "site-production", "action": "restart", "result": "succeeded", "actor": "owner@example.invalid", "detail": "/srv/x"}],
        "reconciliation": {"status": "empty", "coverage": {"status": "not-configured", "configuredSources": 0, "freshSources": 0, "registryDigest": None},
                           "blockers": [{"code": "observation-repository-unavailable", "path": "/srv/x"}]},
        "topology": {"schemaVersion": 1, "readOnly": True,
                     "nodes": [{"id": "host", "kind": "host", "label": "secrethost"},
                               {"id": "site-production", "kind": "workload", "label": "Site", "trustDomain": "personal-managed", "effectiveAccess": "tailnet"}],
                     "edges": [{"source": "host", "target": "site-production", "meaning": "containment"}],
                     "domains": [{"id": "personal-managed", "kind": "managed", "role": None, "state": "active", "workloadIds": ["site-production"]}],
                     "summary": {"accessDrift": 1, "knownResources": 2}},
    }


def alerts(*rows: dict, offset: float = -60) -> dict:
    return {"generatedAt": stamp(offset), "alerts": list(rows)}


def data_files(state: dict, alert_state: object = None) -> dict[str, bytes]:
    sanitised = public.sanitise_state(state, alert_state, PUBLIC_HOSTS, NOW, {"personal-managed": True})
    metrics = public.sanitise_metrics({"hostname": "secrethost", "cpu": {"percent": 5}, "memory": {"percent": 9}, "disk": {"percent": 40, "mount": "/"},
                                       "load": {"one": 0.1, "five": 0.2, "fifteen": 0.3}, "processes": [{"name": "sshd", "pid": 1}],
                                       "network": [{"interface": "tailscale0"}], "timestamp": stamp()})
    return {"dashboard-state.json": json.dumps(sanitised).encode(), "metrics.json": json.dumps(metrics).encode()}


class SanitiseTests(unittest.TestCase):
    def test_private_values_never_reach_the_public_files(self) -> None:
        files = data_files(private_state(), alerts({"id": "storage-usage:/srv/storage", "severity": "page", "detail": "/srv 95%"}))
        public.scan(files, {"secrethost"})
        text = b" ".join(files.values()).decode()
        for leak in ("127.0.0.1", "ts.net", "/srv", "/home", "100.75", "10.0.0.4", "owner@", "secrethost", "sshd", "tailscale0",
                     "vol_secret", "192.168", "evil.example.com", "8099", "imagePin", "configPath", "actor", "detail"):
            self.assertNotIn(leak, text, leak)

    def test_public_shape_keeps_what_the_dashboard_shows(self) -> None:
        state = json.loads(data_files(private_state(), alerts())["dashboard-state.json"])
        site, editor = state["workloads"]
        self.assertTrue(state["publicView"])
        self.assertEqual(("Site", "tailnet", "ok", "migrated"), (site["name"], site["access"]["effective"], site["backup"]["status"], site["migration"]["status"]))
        self.assertEqual({"enabled": True, "mode": "public", "hostname": "example.org"}, site["routes"]["cloudflare"])
        self.assertEqual({}, site["actions"])
        self.assertEqual(("editor", ""), (editor["name"], editor["description"]))
        self.assertEqual("disabled", editor["routes"]["cloudflare"]["mode"])
        self.assertEqual("Host", state["topology"]["nodes"][0]["label"])
        self.assertTrue(state["topology"]["nodes"][1]["agentAvailable"])
        self.assertEqual(1, state["topology"]["summary"]["domainAgentsAvailable"])
        self.assertEqual({"timestamp", "workloadId", "action", "result"}, set(state["events"][0]))

    def test_health_comes_from_fresh_alert_state_only(self) -> None:
        def health(alert_state: object) -> dict:
            return json.loads(data_files(private_state(), alert_state)["dashboard-state.json"])["workloads"][0]["health"]

        self.assertTrue(health(alerts())["ok"])
        self.assertFalse(health(alerts({"id": "health:site-production", "severity": "page"}))["ok"])
        for silent in (None, {}, alerts(offset=-public.STALE_SECONDS - 1), alerts(offset=3600)):
            with self.subTest(silent=silent):
                self.assertEqual({"enabled": False, "ok": None, "lastObservedAt": ""}, health(silent))

    def test_alert_subjects_are_dropped(self) -> None:
        state = json.loads(data_files(private_state(), alerts({"id": "unit-failed:secret.service", "severity": "page", "detail": "x"}))["dashboard-state.json"])
        self.assertEqual([{"id": "unit-failed", "severity": "page", "since": ""}], state["alerts"]["alerts"])

    def test_metrics_keep_only_percentages_and_load(self) -> None:
        metrics = json.loads(data_files(private_state())["metrics.json"])
        self.assertEqual({"timestamp", "cpu", "memory", "disk", "load"}, set(metrics))
        self.assertEqual({"error": "metrics unavailable"}, public.sanitise_metrics(None))


class ScannerTests(unittest.TestCase):
    def refused(self, leak: str) -> None:
        files = data_files(private_state())
        files["metrics.json"] = json.dumps({"note": leak}).encode()
        with self.assertRaises(public.ShowcaseError):
            public.scan(files, {"secrethost"})

    def test_each_forbidden_category_is_refused_raw(self) -> None:
        for leak in ("192.168.1.20", "fd7a:115c:a1e0::1", "box.tail1234.ts.net", "nas.local", "example.org:8443",
                     "/srv/argus/runtime/", "path /etc", "https://example.org", "owner@example.invalid",
                     "ghp_abcdefghijklmnop", "secrethost", "-----BEGIN PRIVATE KEY-----"):
            with self.subTest(leak=leak):
                self.refused(leak)

    def test_forbidden_values_are_refused_when_encoded(self) -> None:
        for leak in ("192.168.1.20", "/srv/argus/runtime/", "secrethost"):
            for encoded in (urllib.parse.quote(leak, safe=""), "".join(f"&#{ord(char)};" for char in leak), base64.b64encode(f"value {leak} value".encode()).decode()):
                with self.subTest(encoded=encoded):
                    self.refused(encoded)

    def test_timestamps_are_not_mistaken_for_addresses(self) -> None:
        public.scan({"dashboard-state.json": b'{"at": "2026-12-11T12:00:00Z"}', "metrics.json": b"{}"}, set())


class AgentPresenceTests(unittest.TestCase):
    def test_only_a_socket_counts_as_an_agent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "personal-managed").mkdir()
            (root / "personal-sandbox").mkdir()
            (root / "personal-sandbox" / "agent.sock").write_text("not a socket")
            server = socket.socket(socket.AF_UNIX)
            self.addCleanup(server.close)
            server.bind(str(root / "personal-managed" / "agent.sock"))
            topology = {"nodes": [{"kind": "workload", "trustDomain": name} for name in ("personal-managed", "personal-sandbox", "work-sandbox")]}
            self.assertEqual({"personal-managed": True, "personal-sandbox": False, "work-sandbox": False}, public.agent_presence(topology, root))


class PublishTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name) / "public-view"
        self.files = {**{name: f"/* {name} */".encode() for name in public.UI_FILES}, **data_files(private_state())}

    def test_publish_writes_a_verified_directory_and_switches_current(self) -> None:
        target = public.publish(self.files, self.output)
        self.assertEqual(target.resolve(), (self.output / "current").resolve())
        self.assertEqual(sorted([*public.ARTIFACT_FILES, "checksums.sha256"]), sorted(path.name for path in target.iterdir()))
        self.assertEqual(target, public.publish(self.files, self.output))

    def test_a_tampered_artifact_is_not_switched_to(self) -> None:
        target = public.publish(self.files, self.output)
        (target / "index.html").write_text("defaced")
        with self.assertRaises(public.ShowcaseError):
            public.publish(self.files, self.output)

    def test_old_artifacts_are_pruned(self) -> None:
        for number in range(public.KEEP_ARTIFACTS + 3):
            target = public.publish({**self.files, "style.css": f"/* {number} */".encode()}, self.output)
            os.utime(target, (NOW + number, NOW + number))
        kept = [path for path in self.output.iterdir() if path.is_dir() and not path.is_symlink()]
        self.assertEqual(public.KEEP_ARTIFACTS, len(kept))
        self.assertTrue((self.output / "current").resolve().is_dir())

    def test_a_refused_build_keeps_the_current_artifact(self) -> None:
        root = Path(self.directory.name) / "root"
        ui = root / "control-plane" / "dashboard" / "public"
        ui.mkdir(parents=True)
        (root / "config").mkdir()
        for name in public.UI_FILES:
            (ui / name).write_text("ui")
        (root / "config" / "exposure.json").write_text("{}")
        before = public.publish(self.files, self.output)
        leaky = private_state()
        leaky["workloads"][0]["id"] = "x"  # still fine
        with unittest.mock.patch.object(public, "sanitise_metrics", return_value={"note": "10.1.2.3"}), self.assertRaises(public.ShowcaseError):
            public.build(root, leaky, NOW)
        self.assertEqual(before.resolve(), (self.output / "current").resolve())

    def test_build_refuses_without_the_generated_dashboard(self) -> None:
        with self.assertRaises(public.ShowcaseError):
            public.build(Path(self.directory.name), private_state(), NOW)


if __name__ == "__main__":
    unittest.main()
