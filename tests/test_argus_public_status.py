"""D035: the public status document holds only allowlisted fields and leaks nothing from the state."""

from __future__ import annotations

import copy
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import argus_public_status as status  # noqa: E402

NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
CONFIG = {"version": 1, "workloads": [{"id": "site", "label": "Site"}, {"id": "editor", "label": "Editor (staging)"}, {"id": "gone", "label": "Gone"}]}
SECRET_DIGEST = "sha256:3d6ac6137f3f7e1f"
OTHER_DIGEST = "sha256:aaaaaaaaaaaa0000"


def workload(workload_id: str, **health: object) -> dict:
    """Shaped like the live dashboard state, with sensitive values in every field the endpoint must drop."""
    return {
        "id": workload_id,
        "name": f"Real name of {workload_id}",
        "description": "private description",
        "access": {"desired": "tailnet", "effective": "tailnet", "urls": ["https://host.tail0000.ts.net:8443"], "lastError": "boom at /srv/argus"},
        "backup": {"destination": "/srv/storage/backups", "env": {"TOKEN": "x"}},
        "health": {"ok": True, "lastObservedAt": "2026-12-13T11:55:00Z", "url": "http://100.64.0.1:3000/health", **health},
        "network": {"internalPort": 3000, "localUrl": "http://127.0.0.1:3000"},
        "paths": {"root": "/srv/workloads/x"},
        "runtime": {"pinnedImage": SECRET_DIGEST, "observedImage": SECRET_DIGEST, "composePath": "/srv/x/compose.yml"},
        "lastAuditEvent": {"actor": "operator@example.com"},
        "manifest": {"security": {"user": "1000"}},
    }


METRICS = {
    "timestamp": "2026-12-13T11:59:30Z",
    "uptimeSeconds": 178157.4,
    "hostname": "secret-host",
    "load": {"one": 1.094, "five": 1.11, "fifteen": 1.0},
    "cpu": {"percent": 27.84},
    "memory": {"percent": 22.9, "totalBytes": 20225425408},
    "disk": {"mount": "/", "percent": 67.2, "usedBytes": 1},
    "network": {"interfaces": [{"name": "tailscale0", "address": "100.75.0.1"}]},
    "processes": [{"command": "python3 server.py"}],
}
ALERTS = {"available": True, "alerts": [{"title": "backup failed for hidden-workload", "detail": "/srv/storage"}]}


class PublicStatusTests(unittest.TestCase):
    def build(self, workloads=None, alerts=ALERTS, metrics=METRICS, config=CONFIG):
        workloads = workloads if workloads is not None else [workload("site"), workload("editor"), workload("hidden-workload")]
        return status.public_status(workloads, alerts, metrics, config, now=NOW)

    def test_the_document_has_exactly_the_allowlisted_keys(self) -> None:
        document = self.build()
        self.assertEqual({"generatedAt", "workloads", "unlistedWorkloads", "openAlerts", "host"}, set(document))
        self.assertEqual({"observedAt", "uptimeSeconds", "load", "cpuPercent", "memoryPercent", "diskPercent"}, set(document["host"]))
        self.assertEqual({"one", "five", "fifteen"}, set(document["host"]["load"]))
        for item in document["workloads"]:
            self.assertEqual({"label", "health", "checkedAt", "inSync"}, set(item))

    def test_only_listed_workloads_appear_under_their_labels(self) -> None:
        document = self.build()
        self.assertEqual(["Site", "Editor (staging)"], [item["label"] for item in document["workloads"]])
        self.assertEqual(1, document["unlistedWorkloads"])

    def test_nothing_sensitive_survives(self) -> None:
        text = json.dumps(self.build())
        for needle in ("sha256", "3d6ac6", "/srv", "100.", "127.0.0.1", "tail0000", "example.com", "TOKEN",
                       "secret-host", "tailscale0", "hidden-workload", "Real name", "private description",
                       "backup failed", "python3", "3000", "\"site\"", "\"editor\""):
            self.assertNotIn(needle, text, needle)

    def test_values_are_reduced(self) -> None:
        document = self.build()
        self.assertEqual({"label": "Site", "health": "healthy", "checkedAt": "2026-12-13T11:55:00Z", "inSync": True}, document["workloads"][0])
        self.assertEqual(1, document["openAlerts"])
        self.assertEqual(178157, document["host"]["uptimeSeconds"])
        self.assertEqual(1.09, document["host"]["load"]["one"])
        self.assertEqual(27.8, document["host"]["cpuPercent"])
        self.assertEqual("2026-12-13T12:00:00Z", document["generatedAt"])

    def test_health_words(self) -> None:
        cases = [
            ({"ok": False}, "failing"),
            ({"lastObservedAt": "2026-12-13T11:00:00Z"}, "stale"),
            ({"ok": None}, "unknown"),
            ({"lastObservedAt": ""}, "unknown"),
            ({"lastObservedAt": "not a time"}, "unknown"),
            ({"lastObservedAt": "2026-12-13T11:55:00"}, "unknown"),
            ({"ok": "yes"}, "unknown"),
        ]
        for health, word in cases:
            with self.subTest(health=health):
                self.assertEqual(word, self.build([workload("site", **health)])["workloads"][0]["health"])

    def test_sync_is_true_false_or_unknown(self) -> None:
        drifted = workload("site")
        drifted["runtime"] = {**drifted["runtime"], "observedImage": OTHER_DIGEST}
        missing = workload("site")
        missing["runtime"] = {"pinnedImage": SECRET_DIGEST, "observedImage": ""}
        self.assertFalse(self.build([drifted])["workloads"][0]["inSync"])
        self.assertIsNone(self.build([missing])["workloads"][0]["inSync"])

    def test_missing_inputs_give_nulls_not_errors(self) -> None:
        document = self.build(workloads=[], alerts=None, metrics={"uptimeSeconds": True, "load": "x"})
        self.assertEqual([], document["workloads"])
        self.assertIsNone(document["openAlerts"])
        self.assertIsNone(document["host"]["uptimeSeconds"])
        self.assertEqual({"one": None, "five": None, "fifteen": None}, document["host"]["load"])
        self.assertIsNone(self.build(alerts={"available": False, "alerts": []})["openAlerts"])

    def test_the_input_is_not_mutated(self) -> None:
        workloads = [workload("site")]
        before = copy.deepcopy(workloads)
        self.build(workloads)
        self.assertEqual(before, workloads)

    def test_a_bad_config_refuses_the_whole_list(self) -> None:
        for config in (
            {"version": 2, "workloads": []},
            {"version": 1, "workloads": [{"id": "Site", "label": "Site"}]},
            {"version": 1, "workloads": [{"id": "site", "label": "<script>"}]},
            {"version": 1, "workloads": [{"id": "site", "label": "x" * 41}]},
            {"version": 1, "workloads": [{"id": "site", "label": "A"}, {"id": "site", "label": "B"}]},
            {"version": 1, "workloads": ["site"]},
        ):
            with self.subTest(config=config), self.assertRaises(status.PublicStatusConfigError):
                self.build(config=config)

    def test_the_shipped_list_is_valid_and_leaves_out_private_workloads(self) -> None:
        config = json.loads((ROOT / "config" / "argus" / "public-status.json").read_text())
        listed = dict(status.public_workloads(config))
        self.assertNotIn("hastur", listed)
        known = {item["id"] for item in json.loads((ROOT / "config" / "workloads.json").read_text())["workloads"]}
        self.assertLessEqual(set(listed), known)


if __name__ == "__main__":
    unittest.main()
