from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def load_script():
    loader = importlib.machinery.SourceFileLoader("argus_storage_health_script", str(ROOT / "scripts" / "argus-storage-health"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


health = load_script()

LSBLK = {"blockdevices": [{"name": "storage", "type": "crypt", "children": [{"name": "sda1", "type": "part", "children": [{"name": "sda", "type": "disk"}]}]}]}


def smart(passed=True, raw=None):
    values = {5: 0, 193: 465084, 197: 0, 198: 0, **(raw or {})}
    return {
        "smartctl": {"exit_status": 0},
        "model_name": "must-not-leak",
        "serial_number": "must-not-leak",
        "smart_status": {"passed": passed},
        "temperature": {"current": 38},
        "ata_smart_attributes": {"table": [{"id": key, "raw": {"value": value}} for key, value in values.items()]},
    }


class Done(SimpleNamespace):
    def __init__(self, stdout="", returncode=0):
        super().__init__(stdout=stdout, returncode=returncode, stderr="")


class ParseTest(unittest.TestCase):
    def test_backing_disk_walks_crypt_and_partition(self) -> None:
        self.assertEqual("sda", health.backing_disk(LSBLK))
        self.assertIsNone(health.backing_disk({"blockdevices": []}))

    def test_summary_keeps_counters_and_drops_identity(self) -> None:
        summary = health.summarize(smart(passed=False, raw={197: 2}))
        self.assertEqual({"passed": False, "exitStatus": 0, "reallocated": 0, "pending": 2, "offlineUncorrectable": 0, "loadCycles": 465084, "temperature": 38}, summary)
        self.assertNotIn("must-not-leak", json.dumps(summary))

    def test_summary_without_smart_status_is_an_error(self) -> None:
        self.assertEqual({"error": "no SMART status"}, health.summarize({"smartctl": {"exit_status": 2}}))


class CollectTest(unittest.TestCase):
    def run_for(self, mounted=True, smart_doc=None):
        def run(argv):
            if argv[0] == "findmnt":
                return Done("/dev/mapper/storage\n") if mounted else Done("", 1)
            if argv[0] == "lsblk":
                return Done(json.dumps(LSBLK))
            if argv[0] == "smartctl":
                self.assertEqual("/dev/sda", argv[-1])
                # smartctl sets status bits for warnings (e.g. bit 6, error log entries) yet still prints JSON
                return Done(json.dumps(smart_doc or smart()), 64)
            raise AssertionError(argv)

        return run

    def test_mounted_disk(self) -> None:
        row = health.disk_health("/srv/storage", self.run_for())
        self.assertEqual(True, row["mounted"])
        self.assertEqual(True, row["passed"])
        self.assertEqual(64, row["exitStatus"])

    def test_unmounted_disk_is_recorded_not_probed(self) -> None:
        self.assertEqual({"mounted": False}, health.disk_health("/srv/storage", self.run_for(mounted=False)))

    def test_failed_smartctl_is_an_error_row(self) -> None:
        run = lambda argv: Done("/dev/mapper/storage\n") if argv[0] == "findmnt" else (Done(json.dumps(LSBLK)) if argv[0] == "lsblk" else None)
        self.assertEqual({"mounted": True, "error": "smartctl unavailable"}, health.disk_health("/srv/storage", run))

    def test_main_writes_world_readable_status(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "config" / "argus").mkdir(parents=True)
            (repo / "config" / "argus" / "host-storage.json").write_text(json.dumps({"mounts": ["/srv/storage"]}))
            self.assertEqual(0, health.main(repo, self.run_for(), now=1_800_000_000.0))
            path = repo / "runtime" / "storage" / "health.json"
            document = json.loads(path.read_text())
            self.assertEqual(0o644, path.stat().st_mode & 0o777)
            self.assertEqual(["health.json"], sorted(p.name for p in path.parent.iterdir()))  # no temp file left
        self.assertEqual("2027-01-15T08:00:00Z", document["checkedAt"])
        self.assertEqual(True, document["disks"]["/srv/storage"]["passed"])

    def test_main_never_writes_through_a_planted_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "config" / "argus").mkdir(parents=True)
            (repo / "config" / "argus" / "host-storage.json").write_text(json.dumps({"mounts": ["/srv/storage"]}))
            storage = repo / "runtime" / "storage"
            storage.mkdir(parents=True)
            victim = repo / "victim"
            victim.write_text("keep")
            for pid_guess in range(os.getpid() - 2, os.getpid() + 3):
                (storage / f"health.json.tmp{pid_guess}").symlink_to(victim)
            self.assertEqual(0, health.main(repo, self.run_for(), now=1_800_000_000.0))
            self.assertEqual("keep", victim.read_text())


class UnitTest(unittest.TestCase):
    def test_units(self) -> None:
        service = (ROOT / "systemd" / "argus-storage-health.service").read_text()
        timer = (ROOT / "systemd" / "argus-storage-health.timer").read_text()
        self.assertIn("ExecStart=/usr/bin/python3 -I /srv/argus/scripts/argus-storage-health\n", service)
        self.assertIn("ReadWritePaths=/srv/argus/runtime/storage", service)
        self.assertIn("PrivateNetwork=true", service)
        self.assertIn("Persistent=true", timer)


if __name__ == "__main__":
    unittest.main()
