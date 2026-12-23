"""`argus operation resolve`: record what actually happened to an indeterminate operation.

An indeterminate mutation keeps its workload's mutation slot until an operator settles it
(OperationLedger.resolve_indeterminate). Preview is read-only; applying needs root on the
server, the exact digest from the preview, and a reason that is kept in the event log.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Callable

from argus_common import audit
from argus_operations import OperationConflict, OperationLedger

EXIT_REFUSAL = 3
EXIT_UNAVAILABLE = 4
OUTCOMES = ("succeeded", "failed")
MAX_REASON = 200
Error = Callable[..., dict[str, Any]]
Success = Callable[..., dict[str, Any]]


def plan_digest(plan: dict[str, Any]) -> str:
    canonical = json.dumps(plan, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def _drop_to_ledger_owner(path: Path) -> None:
    """Write as the ledger's owner so root never creates WAL sidecars the worker cannot open."""
    info = path.stat()
    if os.geteuid() == 0 and info.st_uid != 0:
        os.setgroups([])
        os.setgid(info.st_gid)
        os.setuid(info.st_uid)
    os.umask(0o007)


def resolve_command(
    ledger_path: Path,
    operation_id: str,
    outcome: str,
    reason: str,
    confirm: str,
    *,
    error: Error,
    success: Success,
) -> dict[str, Any]:
    reason = " ".join(reason.split())
    if not reason or len(reason) > MAX_REASON or not reason.isprintable():
        return error("resolve-reason-invalid", f"A short printable --reason (1-{MAX_REASON} characters) is required.", "Say what you verified, for example that the container runs the target image.", exit_code=EXIT_REFUSAL)
    if not ledger_path.is_file():
        return error("operation-ledger-unavailable", "The durable operation ledger is not available in this environment.", "Run this on oreochiserver.", exit_code=EXIT_UNAVAILABLE, retry_safe=True)
    try:
        operation = OperationLedger(ledger_path, require_existing=True, migrate_schema=False, read_only=True).get(operation_id)
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        return error("operation-ledger-unavailable", f"The operation ledger could not be read ({exc.__class__.__name__}).", "Run argus doctor --json.", exit_code=EXIT_UNAVAILABLE)
    if operation is None:
        return error("operation-not-found", "The operation is not in the durable ledger.", "Run argus operation list.", exit_code=EXIT_REFUSAL)
    if operation["state"] != "indeterminate":
        return error("operation-not-indeterminate", f"The operation is {operation['state']}; only an indeterminate operation can be resolved.", "Nothing to do.", exit_code=EXIT_REFUSAL)
    plan = {
        "operationId": operation_id,
        "workloadId": operation["workload_id"],
        "operationType": operation["operation_type"],
        "from": "indeterminate",
        "outcome": outcome,
        "reason": reason,
    }
    digest = plan_digest(plan)
    if not confirm:
        return success(
            "operation.resolve", applied=False, plan=plan, planDigest=digest,
            nextAction=f"Verify the real outcome first, then run sudo argus operation resolve {operation_id} --outcome {outcome} --reason <same reason> --confirm {digest}",
        )
    if os.geteuid() != 0:
        return error("resolve-root-required", "Resolving an operation requires root.", "Re-run with sudo on the server.", exit_code=EXIT_REFUSAL)
    if not hmac.compare_digest(confirm, digest):
        return error("resolve-digest-mismatch", "The confirmation does not match the freshly computed plan; nothing was changed.", "Re-run the preview and pass its digest.", exit_code=EXIT_REFUSAL, data={"command": "operation.resolve", "plan": plan})
    audit("operation.resolve", str(operation["workload_id"]), "requested", actor="operator", operationId=operation_id, outcome=outcome, reason=reason)
    try:
        _drop_to_ledger_owner(ledger_path)
        resolved = OperationLedger(ledger_path, require_existing=True, migrate_schema=False).resolve_indeterminate(operation_id, outcome, reason)
    except OperationConflict:
        return error("operation-changed", "The operation is no longer indeterminate; nothing was changed.", "Run argus operation show.", exit_code=EXIT_REFUSAL)
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        return error("operation-ledger-unavailable", f"The ledger could not be written ({exc.__class__.__name__}).", "Check ledger ownership and retry.", exit_code=EXIT_UNAVAILABLE)
    return success("operation.resolve", applied=True, plan=plan, planDigest=digest, state=resolved["state"], nextAction="The workload accepts new operations again.")


def register(operation_sub: Any, leaf: Callable[..., Any], description: Callable[..., str]) -> None:
    item = leaf(
        operation_sub,
        "resolve",
        help_text="settle an operation whose outcome was never confirmed",
        contract=description(
            "Record what actually happened to an indeterminate operation so its workload accepts new mutations again.",
            "server read-only preview; server mutation with --confirm",
            "root on the server, an indeterminate operation, and what you verified about the workload",
            "--confirm moves only that operation from indeterminate to the outcome you name, and logs your reason",
            "the plan and its digest; then the resulting state",
            "argus operation resolve <id> --outcome succeeded --reason \"container runs the target image\"",
            "an operation that is not indeterminate is refused; nothing else changes",
            "the durable operation ledger on the server",
        ),
    )
    item.add_argument("operation_id")
    item.add_argument("--outcome", required=True, choices=OUTCOMES)
    item.add_argument("--reason", required=True, help="what you verified; kept in the event log")
    item.add_argument("--confirm", default="", help="confirm with the plan digest from the preview")
