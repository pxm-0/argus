import importlib.machinery
import importlib.util
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "argus-m5-hastur-backup"
loader = importlib.machinery.SourceFileLoader("argus_m5_hastur_backup", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
module = importlib.util.module_from_spec(spec)
loader.exec_module(module)


class HasturBackupTest(unittest.TestCase):
    def test_publish_never_follows_a_planted_partial_symlink(self) -> None:
        import os
        import tempfile
        import unittest.mock as mock
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pull, victim = root / "pull", root / "victim"
            pull.mkdir()
            victim.write_text("keep")
            artifact = root / "data-20260101T000000Z.tar.gz"
            artifact.write_bytes(b"plain")
            recipients = root / "r.txt"
            recipients.write_text("age1" + "q" * 58 + "\n")
            (pull / f".{artifact.name}.age.partial").symlink_to(victim)

            def fake_age(argv, **_kw):
                Path(argv[argv.index("-o") + 1]).write_bytes(b"cipher")
                return mock.Mock(returncode=0)

            me = os.getenv("USER") or "root"
            with mock.patch.object(module, "PULL_OWNER", me), \
                 mock.patch.object(module.subprocess, "run", fake_age), \
                 mock.patch.object(module.os, "chown"), mock.patch.object(module.os, "fchown"):
                module.publish_encrypted(artifact, recipients, pull, "data", 14)
            self.assertEqual(victim.read_text(), "keep")
            final = pull / f"{artifact.name}.age"
            self.assertFalse(final.is_symlink())
            self.assertEqual(final.read_bytes(), b"cipher")

    def test_hastur_backs_up_live_volume_data_and_sealed_auth(self) -> None:
        # D030 phase 5: the data lives in the prod cell's volume, not the legacy home directory.
        self.assertEqual(
            {
                "data": {"domain": "personal-managed", "project": "hastur", "service": "hastur", "path": "/app/data"},
                "auth": Path("/etc/argus/workload-credentials/hastur"),
            },
            module.SPECS["hastur"],
        )

    def test_career_ops_streams_its_shared_data_dir_from_the_web_container(self) -> None:
        # The host dir is shared with oreo's CLI; tar runs in the container, never as root on the host.
        self.assertEqual(
            {"data": {"domain": "personal-managed", "project": "career-ops-production", "service": "web", "path": "/data"}},
            module.SPECS["career-ops-production"],
        )
        unit = (ROOT / "templates" / "systemd" / "argus-career-ops-backup.service").read_text()
        self.assertIn("argus-m5-hastur-backup --workload career-ops-production --age-recipient-file", unit)
        self.assertIn("OnFailure=argus-alert-unit@%n.service", unit)

    def test_container_archive_streams_from_the_one_running_container(self) -> None:
        import io
        import tarfile as tarlib
        import unittest.mock as mock
        payload = io.BytesIO()
        with tarlib.open(fileobj=payload, mode="w:gz") as tar:
            info = tarlib.TarInfo("./index.sqlite")
            info.size = 2
            tar.addfile(info, io.BytesIO(b"db"))
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(argv)
            if "ps" in argv:
                return mock.Mock(returncode=0, stdout="a1b2c3d4e5f6\n")
            kwargs["stdout"].write(payload.getvalue())
            return mock.Mock(returncode=0, stderr=b"")

        source = module.SPECS["hastur"]["data"]
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(module.subprocess, "run", fake_run):
            result = module.archive_container(source, Path(directory), "data", "20261125T000000Z")
            self.assertTrue(Path(result["artifactPath"]).exists())
        self.assertIn("unix:///var/lib/argus/personal-managed/docker.sock", calls[1])
        self.assertEqual(["exec", "a1b2c3d4e5f6", "tar", "-C", "/app/data", "-czf", "-", "."], calls[1][-8:])
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(module, "CONTAINER_WAIT_SECONDS", 0), \
                mock.patch.object(module.subprocess, "run", lambda argv, **kw: mock.Mock(returncode=0, stdout="")):
            with self.assertRaises(module.BackupError):
                module.archive_container(source, Path(directory), "data", "20261125T000000Z")
            self.assertEqual([], list(Path(directory).iterdir()))

    def test_waits_for_the_cell_daemon_after_boot(self) -> None:
        # At boot the Persistent timer can fire before the prod cell's rootless daemon is up.
        import unittest.mock as mock
        answers = [mock.Mock(returncode=1, stdout="", stderr="Cannot connect to the Docker daemon"),
                   module.subprocess.TimeoutExpired("docker", 60), mock.Mock(returncode=0, stdout="", stderr=""),
                   mock.Mock(returncode=0, stdout="a1b2c3d4e5f6\n", stderr="")]

        def fake_run(argv, **kwargs):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        sleeps = []
        with mock.patch.object(module.subprocess, "run", fake_run), \
                mock.patch.object(module.time, "sleep", sleeps.append):
            self.assertEqual("a1b2c3d4e5f6", module.running_container(module.SPECS["hastur"]["data"], "data"))
        self.assertEqual([module.CONTAINER_POLL_SECONDS] * 3, sleeps)

    def test_gives_up_at_the_deadline_naming_the_daemon_error(self) -> None:
        import unittest.mock as mock
        down = mock.Mock(returncode=1, stdout="", stderr="Cannot connect to the Docker daemon\n")
        clock = iter([0, 300, 599, 600])
        sleeps = []
        with mock.patch.object(module.subprocess, "run", lambda argv, **kw: down), \
                mock.patch.object(module.time, "monotonic", lambda: next(clock)), \
                mock.patch.object(module.time, "sleep", sleeps.append):
            with self.assertRaisesRegex(module.BackupError, "cell daemon: Cannot connect to the Docker daemon"):
                module.running_container(module.SPECS["hastur"]["data"], "data")
        self.assertEqual(2, len(sleeps))

    def test_two_running_containers_fail_without_waiting(self) -> None:
        import unittest.mock as mock
        two = mock.Mock(returncode=0, stdout="a1b2c3d4e5f6\nb1b2c3d4e5f6\n")
        with mock.patch.object(module.subprocess, "run", lambda argv, **kw: two), \
                mock.patch.object(module.time, "sleep", side_effect=AssertionError("must not wait")):
            with self.assertRaises(module.BackupError):
                module.running_container(module.SPECS["hastur"]["data"], "data")

    def test_pruning_keeps_the_newest_copies_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            names = [f"data-2026073{index}T023500Z.tar.gz" for index in range(5)]
            for name in names:
                (root / name).write_text("x")
            (root / "notes.txt").write_text("keep me")
            removed = module.prune(root, 2)
            self.assertEqual(sorted(names[:3]), sorted(removed))
            self.assertTrue((root / names[4]).exists())
            self.assertTrue((root / "notes.txt").exists())

    def test_pruning_keeps_the_newest_copies_of_each_part(self) -> None:
        # "data-*" sorts after "auth-*", so a shared limit would drop every auth archive.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stamps = [f"202612{day:02d}T023500Z" for day in range(1, 17)]
            for part in ("data", "auth"):
                for stamp in stamps:
                    (root / f"{part}-{stamp}.tar.gz").write_text("x")
            (root / "data-unstamped.tar.gz").write_text("keep me")
            removed = module.prune(root, 14)
            expected = [f"{part}-{stamp}.tar.gz" for part in ("data", "auth") for stamp in stamps[:2]]
            self.assertEqual(sorted(expected), sorted(removed))
            for part in ("data", "auth"):
                self.assertEqual(14, len(list(root.glob(f"{part}-202612*.tar.gz"))))
            self.assertTrue((root / "data-unstamped.tar.gz").exists())

    def test_pruning_counts_pre_rename_archives_with_the_renamed_part(self) -> None:
        # Before #410 archives were <part>-<stamp>; they must age out with <workload>-<part>, not pile up.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "hastur"
            root.mkdir()
            old = [f"data-202611{day:02d}T023500Z.tar.gz" for day in range(20, 30)]
            new = [f"hastur-data-202612{day:02d}T023500Z.tar.gz" for day in range(1, 6)]
            for name in old + new + ["auth-20261114T210706Z.tar.gz"]:
                (root / name).write_text("x")
            removed = module.prune(root, 14)
            self.assertEqual(sorted(old[:1]), sorted(removed))
            self.assertTrue((root / "auth-20261114T210706Z.tar.gz").exists())
            self.assertEqual(14, len(list(root.glob("*data-*.tar.gz"))))

    def test_archive_is_verified_before_it_counts(self) -> None:
        script = SCRIPT.read_text()
        self.assertIn("getmembers", script)
        self.assertIn("partial", script)

    def test_missing_source_path_fails_loudly(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(module.BackupError):
                module.archive_one(Path(directory) / "missing", Path(directory), "hastur-data", "stamp", "data")

    def test_backup_writes_both_archives_and_prunes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data_source = root / "source-data"
            auth_source = root / "source-auth"
            data_source.mkdir()
            auth_source.mkdir()
            (data_source / "records.json").write_text("[]")
            (auth_source / "session.json").write_text("{}")

            originals = (
                module.BACKUP_ROOT,
                module.os.geteuid,
                module.SPECS,
                module.ensure_root_directory,
            )
            module.BACKUP_ROOT = root / "backups"
            module.os.geteuid = lambda: 0
            module.SPECS = {"hastur": {"data": data_source, "auth": auth_source}}
            module.ensure_root_directory = lambda path: path.mkdir(parents=True, exist_ok=True)
            try:
                result = module.backup("hastur")
            finally:
                (
                    module.BACKUP_ROOT,
                    module.os.geteuid,
                    module.SPECS,
                    module.ensure_root_directory,
                ) = originals

            self.assertTrue(result["verified"])
            self.assertEqual({"hastur-data", "hastur-auth"}, {a["name"] for a in result["artifacts"]})
            for artifact in result["artifacts"]:
                path = Path(artifact["artifactPath"])
                self.assertRegex(path.name, rf"^{artifact['name']}-\d{{8}}T\d{{6}}Z\.tar\.gz$")
                self.assertTrue(path.exists())
            # The restore layout is unchanged: the tar holds the part's directory, not the file prefix.
            auth = next(a for a in result["artifacts"] if a["name"] == "hastur-auth")
            with module.tarfile.open(auth["artifactPath"]) as tar:
                self.assertIn("auth/session.json", tar.getnames())

    def test_units_are_root_owned_and_paired(self) -> None:
        service = (ROOT / "templates" / "systemd" / "argus-hastur-backup.service").read_text()
        timer = (ROOT / "templates" / "systemd" / "argus-hastur-backup.timer").read_text()
        self.assertIn("User=root", service)
        self.assertIn("--workload hastur", service)
        self.assertIn("ExecStart=/opt/argus/current/scripts/argus-m5-hastur-backup", service)
        self.assertIn("--age-recipient-file /etc/argus/snapshot-recipients.txt", service)
        self.assertIn("OnFailure=argus-alert-unit@%n.service", service)
        self.assertNotIn("/srv/argus", service)
        self.assertIn("Persistent=true", timer)
        self.assertIn("Unit=argus-hastur-backup.service", timer)


if __name__ == "__main__":
    unittest.main()
