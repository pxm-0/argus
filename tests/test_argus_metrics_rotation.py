import gzip
import importlib.util
from pathlib import Path
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "control-plane" / "monitoring" / "collect_metrics.py"
spec = importlib.util.spec_from_file_location("collect_metrics", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class RotateHistoryTests(unittest.TestCase):
    def test_small_file_is_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            history = Path(temporary) / "metrics.jsonl"
            history.write_text("a\n")
            module.rotate_history(history, max_bytes=100)
            self.assertEqual("a\n", history.read_text())

    def test_full_file_is_compressed_and_old_archives_pruned(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            history = Path(temporary) / "metrics.jsonl"
            for stamp in ("20200101T000000Z", "20200102T000000Z"):
                history.with_name(f"metrics-{stamp}.jsonl.gz").write_bytes(b"")
            history.write_text("payload\n")
            module.rotate_history(history, max_bytes=1, keep=2)
            archives = sorted(history.parent.glob("metrics-*.jsonl.gz"))
            self.assertFalse(history.exists())
            self.assertEqual(2, len(archives))
            self.assertEqual("metrics-20200102T000000Z.jsonl.gz", archives[0].name)
            self.assertEqual(b"payload\n", gzip.decompress(archives[1].read_bytes()))


if __name__ == "__main__":
    unittest.main()
