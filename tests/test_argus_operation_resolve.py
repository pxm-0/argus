from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import argus_cli  # noqa: E402
import argus_cli_resolve as resolve  # noqa: E402
from argus_operations import OperationConflict, OperationLedger  # noqa: E402

REASON = "container runs the target image and is healthy"


class ResolveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "operations.sqlite3"
        self.ledger = OperationLedger(self.path)
        self.stuck = self.indeterminate("idem-stuck")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def create(self, key: str, workload_id: str = "demo") -> str:
        operation, _ = self.ledger.create(
            workload_id=workload_id, trust_domain="personal-sandbox", operation_type="workload.restart",
            requested_by="operator@example.com", parameters={}, preview_digest="preview",
            expected_revision="revision", policy_version="1", idempotency_key=key,
        )
        return str(operation["operation_id"])

    def indeterminate(self, key: str) -> str:
        operation_id = self.create(key)
        self.ledger.transition(operation_id, {"awaiting-approval"}, "queued")
        self.ledger.claim(operation_id)
        self.ledger.mark_dispatch_indeterminate(operation_id)
        return operation_id

    def run_resolve(self, operation_id: str, outcome: str = "succeeded", reason: str = REASON, confirm: str = "") -> dict:
        return resolve.resolve_command(
            self.path, operation_id, outcome, reason, confirm, error=argus_cli._error, success=argus_cli._success,
        )

    def digest_for(self, outcome: str = "succeeded") -> str:
        return self.run_resolve(self.stuck, outcome)["data"]["planDigest"]

    def test_an_indeterminate_operation_blocks_its_workload_until_resolved(self) -> None:
        with self.assertRaises(OperationConflict):
            self.create("idem-next")
        self.ledger.resolve_indeterminate(self.stuck, "succeeded", REASON)
        self.create("idem-next")

    def test_resolving_records_state_reason_and_event(self) -> None:
        resolved = self.ledger.resolve_indeterminate(self.stuck, "failed", REASON)
        self.assertEqual("failed", resolved["state"])
        self.assertEqual("operator-resolved-failed", resolved["error_class"])
        self.assertIn(REASON, resolved["redacted_summary"])
        last = self.ledger.events(self.stuck)[-1]
        self.assertEqual("failed", last["state"])
        self.assertIn(REASON, last["redacted_detail"])

    def test_success_clears_the_error_class(self) -> None:
        self.assertIsNone(self.ledger.resolve_indeterminate(self.stuck, "succeeded", REASON)["error_class"])

    def test_only_an_indeterminate_operation_can_be_resolved(self) -> None:
        pending = self.create("idem-pending", "other")
        with self.assertRaises(OperationConflict):
            self.ledger.resolve_indeterminate(pending, "succeeded", REASON)
        self.ledger.resolve_indeterminate(self.stuck, "succeeded", REASON)
        with self.assertRaises(OperationConflict):
            self.ledger.resolve_indeterminate(self.stuck, "failed", REASON)

    def test_outcome_and_reason_are_validated(self) -> None:
        with self.assertRaises(ValueError):
            self.ledger.resolve_indeterminate(self.stuck, "running", REASON)
        with self.assertRaises(ValueError):
            self.ledger.resolve_indeterminate(self.stuck, "succeeded", "   ")

    def test_preview_changes_nothing_and_names_the_confirmation(self) -> None:
        result = self.run_resolve(self.stuck)
        self.assertTrue(result["ok"])
        self.assertFalse(result["data"]["applied"])
        self.assertIn(result["data"]["planDigest"], result["data"]["nextAction"])
        self.assertEqual("indeterminate", self.ledger.get(self.stuck)["state"])

    def test_the_digest_binds_the_outcome_and_reason(self) -> None:
        self.assertNotEqual(self.digest_for("succeeded"), self.digest_for("failed"))
        self.assertNotEqual(
            self.run_resolve(self.stuck, reason="a")["data"]["planDigest"],
            self.run_resolve(self.stuck, reason="b")["data"]["planDigest"],
        )

    def test_applying_requires_root(self) -> None:
        with patch.object(resolve.os, "geteuid", return_value=1000):
            result = self.run_resolve(self.stuck, confirm=self.digest_for())
        self.assertEqual("resolve-root-required", result["error"]["code"])
        self.assertEqual("indeterminate", self.ledger.get(self.stuck)["state"])

    def test_a_wrong_digest_changes_nothing(self) -> None:
        with patch.object(resolve.os, "geteuid", return_value=0):
            result = self.run_resolve(self.stuck, confirm="sha256:" + "0" * 64)
        self.assertEqual("resolve-digest-mismatch", result["error"]["code"])
        self.assertEqual("indeterminate", self.ledger.get(self.stuck)["state"])

    def test_a_failed_write_is_reported_not_raised(self) -> None:
        digest = self.digest_for()
        with patch.object(resolve.os, "geteuid", return_value=0), patch.object(resolve, "_drop_to_ledger_owner"), patch.object(resolve, "audit"), \
                patch.object(OperationLedger, "resolve_indeterminate", side_effect=sqlite3.OperationalError("database is locked")):
            result = self.run_resolve(self.stuck, confirm=digest)
        self.assertEqual("operation-ledger-unavailable", result["error"]["code"])
        self.assertEqual("indeterminate", self.ledger.get(self.stuck)["state"])

    def test_applying_resolves_audits_and_unblocks(self) -> None:
        digest = self.digest_for()
        with patch.object(resolve.os, "geteuid", return_value=0), patch.object(resolve, "_drop_to_ledger_owner"), patch.object(resolve, "audit") as audit:
            result = self.run_resolve(self.stuck, confirm=digest)
        self.assertTrue(result["data"]["applied"])
        self.assertEqual("succeeded", result["data"]["state"])
        self.assertEqual("succeeded", self.ledger.get(self.stuck)["state"])
        audit.assert_called_once()
        self.create("idem-next")
        again = self.run_resolve(self.stuck)
        self.assertEqual("operation-not-indeterminate", again["error"]["code"])

    def test_unknown_operation_and_bad_reason_are_refused(self) -> None:
        self.assertEqual("operation-not-found", self.run_resolve("00000000-0000-0000-0000-000000000000")["error"]["code"])
        self.assertEqual("resolve-reason-invalid", self.run_resolve(self.stuck, reason="x" * 201)["error"]["code"])
        self.assertEqual("resolve-reason-invalid", self.run_resolve(self.stuck, reason="")["error"]["code"])

    def test_missing_ledger_is_unavailable(self) -> None:
        result = resolve.resolve_command(
            Path(self.directory.name) / "absent.sqlite3", self.stuck, "succeeded", REASON, "",
            error=argus_cli._error, success=argus_cli._success,
        )
        self.assertEqual("operation-ledger-unavailable", result["error"]["code"])

    def test_the_command_is_registered_with_required_arguments(self) -> None:
        parser = argus_cli.build_parser()
        args = parser.parse_args(["operation", "resolve", self.stuck, "--outcome", "succeeded", "--reason", REASON])
        self.assertEqual(("resolve", "succeeded", ""), (args.operation_command, args.outcome, args.confirm))
        with self.assertRaises(argus_cli.CliInvocationError):
            parser.parse_args(["operation", "resolve", self.stuck, "--outcome", "running", "--reason", REASON])


if __name__ == "__main__":
    unittest.main()
