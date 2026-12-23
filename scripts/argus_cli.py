#!/usr/bin/env python3
"""Stable deterministic Argus operator command dispatcher."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, TextIO
from urllib.parse import urlparse

import argus_cli_alerts
import argus_cli_format
import argus_cli_op
import argus_cli_m1
import argus_cli_resolve
import argus_cli_status
from argus_access_state import merge_access, read_overlay
from argus_collectors import CURRENT_PROTOCOL_VERSION
from argus_common import is_server_checkout
from argus_estate_refresh import EstateRefreshError, create_request, status_summary
from argus_migrations import MigrationError, create_draft, migration_preview
from argus_observations import PREVIOUS_REPOSITORY_VERSION, REPOSITORY_VERSION, ObservationError, ObservationRepository, digest, load_registry
from argus_operations import OperationLedger, SCHEMA_VERSION
from argus_reconciliation import reconcile
import argus_release
import argus_totp
from argus_workload_retire import RetireError, quiet_runner, retire


TAILSCALE_HTTPS_URL = re.compile(
    r"^https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.ts\.net(?::[1-9][0-9]{0,4})?/?$"
)
SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
OPERATION_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MAX_JSON_BYTES = 65536
MAX_JSON_DEPTH = 128
OPERATIONS_SCHEMA_VERSION = SCHEMA_VERSION
REQUIRED_ESTATE_SOURCES = (
    "rootful-docker",
    "rootless-docker",
    "system-systemd",
    "user-systemd",
    "cron",
    "process-listeners",
    "proxy-overlay",
    "configured-roots",
)
EXIT_INTERNAL = 1
EXIT_INVOCATION = 2
EXIT_REFUSAL = 3
EXIT_UNAVAILABLE = 4
EXIT_INDETERMINATE = 5
Runner = Callable[[list[str], Path], subprocess.CompletedProcess[str]]


class CliInvocationError(ValueError):
    pass


class DuplicateJsonKey(ValueError):
    pass


class ArgusArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliInvocationError(message)


def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateJsonKey
        result[key] = value
    return result


def reject_excessive_json_depth(content: str) -> None:
    depth = 0
    in_string = False
    escaped = False
    for character in content:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ValueError("JSON nesting exceeds the deterministic depth limit")
        elif character in "]}":
            depth -= 1
            if depth < 0:
                raise ValueError("JSON delimiters are unbalanced")
    if in_string or depth != 0:
        raise ValueError("JSON structure is incomplete")


def load_json(repo: Path, relative: str) -> Any:
    path = repo / relative
    content = path.read_bytes()
    if len(content) > MAX_JSON_BYTES:
        raise ValueError(f"{relative} exceeds the bounded input limit")
    decoded = content.decode("utf-8")
    reject_excessive_json_depth(decoded)
    return json.loads(decoded, object_pairs_hook=reject_duplicate_keys)


def safe_text(value: Any, *, default: str = "", maximum: int = 128) -> str:
    if value is None and default:
        return default
    if not isinstance(value, str) or len(value) > maximum or any(ord(character) < 32 for character in value):
        raise ValueError("unsafe text field")
    return value


def object_at(value: Any, key: str) -> dict[str, Any]:
    child = value.get(key, {}) if isinstance(value, dict) else None
    if not isinstance(child, dict):
        raise ValueError(f"{key} must be an object")
    return child


def _error(
    code: str,
    problem: str,
    next_action: str,
    *,
    exit_code: int,
    authority: str = "none",
    retry_safe: bool = False,
    evidence_id: str = "",
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {
        "authority": authority,
        "code": code,
        "message": problem,
        "nextAction": next_action,
        "retrySafe": retry_safe,
    }
    if evidence_id:
        error["evidenceId"] = evidence_id
    result = {
        "error": error,
        "exitCode": exit_code,
        "ok": False,
        "schemaVersion": 1,
    }
    if data is not None:
        result["data"] = data
    return result


def _success(command: str, **data: Any) -> dict[str, Any]:
    return {"data": {"command": command, **data}, "ok": True, "schemaVersion": 1}


def config_error(name: str, exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, FileNotFoundError):
        return _error(
            f"{name}-missing",
            f"The required {name} configuration is unavailable.",
            "Run from a reviewed Argus checkout or set ARGUS_ROOT.",
            exit_code=EXIT_UNAVAILABLE,
        )
    if isinstance(exc, (PermissionError, UnicodeError, OSError)):
        return _error(
            f"{name}-unreadable",
            f"The required {name} configuration cannot be read safely.",
            "Check the Argus root and file permissions without printing its contents.",
            exit_code=EXIT_UNAVAILABLE,
        )
    return _error(
        f"{name}-invalid",
        f"The required {name} configuration is invalid bounded JSON.",
        "Validate the reviewed JSON configuration and retry.",
        exit_code=EXIT_REFUSAL,
    )


def dashboard_url(repo: Path) -> dict[str, Any]:
    try:
        routes = load_json(repo, "config/routes.json")
    except (FileNotFoundError, PermissionError, UnicodeError, OSError, DuplicateJsonKey, json.JSONDecodeError, RecursionError, ValueError) as exc:
        result = config_error("dashboard-routes", exc)
        if isinstance(exc, DuplicateJsonKey):
            result["error"]["message"] = "The dashboard route configuration contains duplicate JSON fields."
        return result
    if not isinstance(routes, dict):
        return _error(
            "dashboard-routes-invalid",
            "The dashboard route configuration must be a JSON object.",
            "Validate config/routes.json against the reviewed route contract.",
            exit_code=EXIT_REFUSAL,
        )
    dashboard = routes.get("dashboard")
    if not isinstance(dashboard, dict):
        return _error(
            "dashboard-route-unconfigured",
            "No dashboard route is configured.",
            "Review the private Tailscale Serve route on oreochiserver.",
            exit_code=EXIT_REFUSAL,
        )
    observed = routes.get("observed")
    funnel = observed.get("funnel") if isinstance(observed, dict) else None
    if (
        not isinstance(funnel, dict)
        or funnel.get("enabled") is not False
        or funnel.get("allowedInP0") is not False
        or funnel.get("url", "") != ""
        or funnel.get("target", "") != ""
    ):
        return _error(
            "dashboard-funnel-state-unsafe",
            "The dashboard route cannot be confirmed tailnet-only.",
            "Confirm Funnel is disabled on oreochiserver and record the reviewed observation.",
            exit_code=EXIT_REFUSAL,
        )
    url = dashboard.get("url")
    try:
        parsed = urlparse(url) if isinstance(url, str) else None
        port_valid = parsed is not None and (parsed.port is None or 1 <= parsed.port <= 65535)
    except ValueError:
        parsed = None
        port_valid = False
    if (
        dashboard.get("bind") != "tailscale"
        or not parsed
        or not isinstance(url, str)
        or not TAILSCALE_HTTPS_URL.fullmatch(url)
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
        or not port_valid
    ):
        return _error(
            "dashboard-private-route-invalid",
            "The configured dashboard URL is not an approved private HTTPS route.",
            "Inspect Tailscale Serve on oreochiserver and update routes through a reviewed PR.",
            exit_code=EXIT_REFUSAL,
        )
    return _success(
        "dashboard.url",
        access="configured-tailnet",
        effectiveState="unverified",
        source="config/routes.json",
        url=url,
    )


def workload_records(repo: Path) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any], dict[str, Any]] | dict[str, Any]:
    try:
        workload_config = load_json(repo, "config/workloads.json")
        privacy = load_json(repo, "config/privacy.json")
        access = merge_access(load_json(repo, "config/access.json"), read_overlay(repo / "config"))
        classification = load_json(repo, "config/argus/workload-classification.json")
    except (FileNotFoundError, PermissionError, UnicodeError, OSError, DuplicateJsonKey, json.JSONDecodeError, RecursionError, ValueError) as exc:
        return config_error("workload-registry", exc)
    workloads = workload_config.get("workloads") if isinstance(workload_config, dict) else None
    if (
        not isinstance(workloads, list)
        or not all(isinstance(item, dict) for item in workloads)
        or not all(isinstance(item.get("id"), str) and SAFE_ID.fullmatch(item["id"]) for item in workloads)
        or len({item["id"] for item in workloads}) != len(workloads)
        or not all(isinstance(value, dict) for value in (privacy, access, classification))
    ):
        return _error(
            "workload-registry-invalid",
            "The workload registry does not contain a valid workload list.",
            "Validate config/workloads.json and retry.",
            exit_code=EXIT_REFUSAL,
        )
    return workloads, privacy, access, classification


def estate_command(repo: Path, action: str) -> dict[str, Any]:
    records = workload_records(repo)
    if isinstance(records, dict):
        return records
    workloads, _, _, _ = records
    workload_ids = sorted(item["id"] for item in workloads)
    coverage = {
        "actionBlockers": ["configured-source-coverage-incomplete"],
        "complete": False,
        "configuredWorkloadCount": len(workload_ids),
        "configuredWorkloadIds": workload_ids,
        "freshSources": [],
        "legacyRefreshScope": "rootful-compose-containers-only",
        "requiredSources": list(REQUIRED_ESTATE_SOURCES),
    }
    reconciliation: dict[str, Any] | None = None
    registry_path = repo / "config" / "argus" / "observation-sources.json"
    database = observations_db_path(repo)
    if registry_path.is_file() and database.is_file():
        try:
            registry = load_registry(registry_path, repo)
            with ObservationRepository(database, read_only=True) as repository:
                reconciliation = reconcile(
                    repo,
                    repository,
                    registry,
                    explicit_clock=os.environ.get("ARGUS_OBSERVATIONS_CLOCK"),
                )
        except (ObservationError, OSError, ValueError, sqlite3.Error):
            reconciliation = {
                "schemaVersion": 1,
                "status": "unavailable",
                "observationState": "incomplete",
                "blockers": [{"code": "observation-repository-unavailable"}],
                "safeToMoveWorkloads": False,
                "mutationAuthority": "none",
            }
            reconciliation["evidenceDigest"] = digest(reconciliation)
    if reconciliation is not None and reconciliation.get("status") != "unavailable":
        source_rows = reconciliation.get("coverage", {}).get("sources", [])
        coverage["complete"] = reconciliation.get("coverage", {}).get("status") == "complete"
        coverage["freshSources"] = [
            row["sourceId"] for row in source_rows if row.get("state") == "fresh"
        ]
        coverage["actionBlockers"] = [
            code for code in sorted({
                entry["code"] for entry in reconciliation.get("blockers", [])
                if isinstance(entry, dict) and isinstance(entry.get("code"), str)
            })
        ]
    if action == "refresh":
        try:
            request = create_request(repo, requested_by="local-cli")
        except (EstateRefreshError, OSError):
            return _error(
                "estate-refresh-request-unavailable",
                "The configured-estate refresh request could not be queued safely.",
                "Check the local Argus runtime directory and the estate-refresh service.",
                exit_code=EXIT_UNAVAILABLE,
                authority="estate-refresh-coordinator",
                retry_safe=True,
            )
        return _success(
            "estate.refresh",
            request=request,
            coverage=coverage,
            observationState=(reconciliation or {}).get("observationState", "incomplete"),
            safeToMoveWorkloads=False,
            nextAction="Run argus estate status after the coordinator finishes the queued request.",
        )
    refresh = status_summary(repo)
    safe_to_move = (reconciliation or {}).get("safeToMoveWorkloads", False)
    # status is the summary; coverage adds the per-source reconciliation table.
    detail = {"reconciliation": reconciliation} if action == "coverage" and reconciliation is not None else {}
    return _success(
        f"estate.{action}",
        coverage=coverage,
        observationState=(reconciliation or {}).get("observationState", "incomplete"),
        safeToMoveWorkloads=safe_to_move,
        refresh=refresh,
        nextAction=estate_next_action(refresh, coverage, safe_to_move),
        **detail,
    )


def estate_next_action(refresh: dict[str, Any], coverage: dict[str, Any], safe_to_move: bool) -> str:
    if refresh.get("state") == "never-run":
        return "Run argus estate refresh to queue the first whole-estate collection."
    if refresh.get("state") == "failed":
        return "Check the estate-refresh service on the server, then run argus estate refresh."
    if safe_to_move:
        return "Coverage is complete; preview a move with argus workload move preview <id>."
    blockers = ", ".join(coverage["actionBlockers"]) or "missing or stale sources"
    return f"Resolve {blockers} (per source: argus estate coverage), then run argus estate refresh."


def workload_list(repo: Path) -> dict[str, Any]:
    records = workload_records(repo)
    if isinstance(records, dict):
        return records
    workloads, privacy, access, classification = records
    rows: list[dict[str, Any]] = []
    try:
        privacy_rows = object_at(privacy, "workloads")
        access_rows = object_at(access, "workloads")
        classification_rows = object_at(classification, "workloads")
        for item in workloads:
            workload_id = item["id"]
            privacy_row = privacy_rows.get(workload_id, {})
            access_row = access_rows.get(workload_id, {})
            classification_row = classification_rows.get(workload_id, {})
            migration = item.get("migration", {})
            aliases = item.get("aliases", [])
            if not all(isinstance(value, dict) for value in (privacy_row, access_row, classification_row, migration)):
                raise ValueError("workload policy row must be an object")
            if not isinstance(aliases, list) or not all(isinstance(alias, str) and SAFE_ID.fullmatch(alias) for alias in aliases):
                raise ValueError("workload aliases must be a list of IDs")
            rows.append(
                {
                    "aliases": list(aliases),
                    "desiredAccess": safe_text(access_row.get("desired", "")),
                    "effectiveAccess": safe_text(access_row.get("effective", "")),
                    "id": workload_id,
                    "kind": safe_text(item.get("kind", "")),
                    "lifecycle": safe_text(item.get("lifecycle", "")),
                    "migrationStatus": safe_text(migration.get("status", "")),
                    "name": safe_text(item.get("name"), default=workload_id),
                    "privacy": safe_text(privacy_row.get("privacy", "")),
                    "trustDomain": safe_text(classification_row.get("trustDomain", "")),
                }
            )
    except (KeyError, ValueError):
        return _error(
            "workload-registry-invalid",
            "A workload or policy field violates the stable CLI contract.",
            "Validate the canonical workload, privacy, access, and classification records.",
            exit_code=EXIT_REFUSAL,
        )
    return _success("workload.list", workloads=sorted(rows, key=lambda item: item["id"]))


def workload_show(repo: Path, workload_id: str) -> dict[str, Any]:
    listing = workload_list(repo)
    if not listing["ok"]:
        return listing
    item = next((row for row in listing["data"]["workloads"] if row["id"] == workload_id), None)
    if item is None:
        return _error(
            "workload-not-found",
            "The requested workload is not in the canonical registry.",
            "Run argus workload list and retry with an exact workload ID.",
            exit_code=EXIT_REFUSAL,
        )
    try:
        manifest = load_json(repo, f"workloads/{workload_id}/manifest.json")
    except FileNotFoundError:
        manifest = {}
    except (PermissionError, UnicodeError, OSError, DuplicateJsonKey, json.JSONDecodeError, RecursionError, ValueError) as exc:
        return config_error("workload-manifest", exc)
    operations = manifest.get("operations", {}) if isinstance(manifest, dict) else None
    if not isinstance(operations, dict):
        return _error(
            "workload-manifest-invalid",
            "The workload operations manifest has the wrong shape.",
            "Validate the reviewed workload manifest and retry.",
            exit_code=EXIT_REFUSAL,
        )
    capabilities = {
        key: bool(value.get("allowed"))
        for key, value in operations.items()
        if isinstance(key, str) and isinstance(value, dict) and isinstance(value.get("allowed"), bool)
    }
    return _success("workload.show", workload={**item, "capabilities": capabilities})


def operation_ledger_path(repo: Path) -> Path:
    configured = os.environ.get("ARGUS_OPERATIONS_DB", "").strip()
    if configured:
        return Path(configured)
    if is_server_checkout(repo):
        return Path("/var/lib/argus/control/operations.sqlite3")
    return repo / "runtime" / "argus" / "m5" / "operations.sqlite3"


def migration_ledger(repo: Path) -> OperationLedger | dict[str, Any] | None:
    """None when no ledger exists; a typed error when one exists but cannot be used."""
    path = operation_ledger_path(repo)
    if not path.is_file():
        return None
    try:
        return OperationLedger(
            path,
            require_existing=True,
            migrate_schema=False,
            read_only=True,
        )
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        return _error(
            "migration-ledger-unreadable",
            "The migration ledger exists but is unreadable, corrupt, or an incompatible schema.",
            "Check the read-only ledger path and run argus doctor --json; do not treat the move as not started.",
            exit_code=EXIT_UNAVAILABLE,
            retry_safe=True,
        )


def move_preview(repo: Path, workload_id: str) -> dict[str, Any]:
    shown = workload_show(repo, workload_id)
    if not shown["ok"]:
        return shown
    workload = shown["data"]["workload"]
    ledger = migration_ledger(repo)
    if isinstance(ledger, dict):
        return ledger
    if ledger is None:
        return _success(
            "workload.move.preview",
            workloadId=workload_id,
            migrationId=None,
            phase="not-started",
            currentAuthority=workload.get("trustDomain") or "unknown",
            eligibleTargets=[],
            eligible=False,
            blockers=["migration-ledger-unavailable"],
            retrySafe=True,
            statusCommand=f"argus workload move status {workload_id} --json",
            recoveryCommand=f"argus workload move preview {workload_id} --json",
            nextAction="Run the reviewed migration coordinator on oreochiserver before creating a dashboard-approved move.",
        )
    active = ledger.list_active_migrations()
    parent = next(
        (item for item in active if item.get("workload_id") == workload_id), None
    )
    completed = False
    if parent is None:
        history = ledger.list_migrations_for_workload(workload_id)
        if history and history[0].get("phase") == "succeeded":
            parent = history[0]
            completed = True
    if parent is not None:
        phase = str(parent.get("phase", "unknown"))
        try:
            authority = ledger.runtime_domain(
                workload_id, str(parent.get("source_trust_domain", "legacy-rootful"))
            )
        except (OSError, ValueError):
            authority = str(parent.get("source_trust_domain", "unknown"))
        return _success(
            "workload.move.preview",
            workloadId=workload_id,
            migrationId=parent.get("migration_id"),
            phase=phase,
            currentAuthority=authority,
            eligibleTargets=[] if completed else [parent.get("target_trust_domain")],
            eligible=False,
            rollbackEligible=phase
            in {
                "source-fenced", "target-preparing", "target-starting",
                "target-verified", "route-switching", "authority-committed",
                "canonical-committed", "verifying", "succeeded",
            },
            blockers=["migration-completed"] if completed else ["migration-already-active"],
            retrySafe=phase not in {"indeterminate"},
            previewDigest=parent.get("preview_digest", ""),
            expectedRevision=parent.get("expected_revision", ""),
            policyVersion=parent.get("policy_version", ""),
            observationDigest=parent.get("observation_digest", ""),
            sourceTrustDomain=parent.get("source_trust_domain", ""),
            targetTrustDomain=parent.get("target_trust_domain", ""),
            statusCommand=f"argus workload move status {workload_id} --json",
            recoveryCommand=f"argus workload move status {workload_id} --json",
            nextAction=(
                "Use the private dashboard to inspect the completed migration or approve its fenced rollback; the CLI cannot grant authority."
                if completed
                else "Use the private dashboard to inspect, approve, or roll back the active migration; the CLI cannot grant authority."
            ),
        )
    preview = migration_preview(repo, ledger, workload_id)
    return _success(
        "workload.move.preview",
        migrationId=None,
        statusCommand=f"argus workload move status {workload_id} --json",
        recoveryCommand=f"argus workload move preview {workload_id} --json",
        nextAction=(
            "Create an inert draft, then use the private dashboard for step-up approval."
            if preview.get("eligible")
            else "Resolve the listed preflight blockers and run preview again."
        ),
        **preview,
    )


def migration_context(action: str, workload_id: str, preview: dict[str, Any], *, retry_safe: bool) -> dict[str, Any]:
    data = preview["data"]
    return {
        **data,
        "command": f"workload.move.{action}",
        "retrySafe": retry_safe,
        "workloadId": workload_id,
    }


def move_command(repo: Path, action: str, workload_id: str, confirmation: str = "") -> dict[str, Any]:
    preview = move_preview(repo, workload_id)
    if not preview["ok"]:
        return preview
    data = migration_context(action, workload_id, preview, retry_safe=True)
    if action == "preview":
        return preview
    if action == "status":
        return {"data": data, "ok": True, "schemaVersion": 1}
    if action == "preflight":
        if data.get("eligible"):
            return {"data": data, "ok": True, "schemaVersion": 1}
        return _error(
            "workload-move-preflight-blocked",
            "Fresh configured-source coverage or the migration eligibility contract is unavailable.",
            "Run argus workload move preview and argus estate coverage.",
            exit_code=EXIT_REFUSAL,
            authority=str(data["currentAuthority"]),
            retry_safe=True,
            data=data,
        )
    if confirmation != workload_id:
        return _error(
            "workload-move-confirmation-required",
            "The inert migration draft lacks the exact workload confirmation.",
            f"Review the preview, then pass --confirm {workload_id} to create an inert dashboard handoff draft.",
            exit_code=EXIT_REFUSAL,
            authority=str(data["currentAuthority"]),
            data=migration_context(action, workload_id, preview, retry_safe=True),
        )
    if action == "apply":
        if data.get("migrationId"):
            return _error(
                (
                    "workload-move-already-managed"
                    if data.get("phase") == "succeeded"
                    else "workload-move-already-active"
                ),
                (
                    "The workload is already in its managed target; use the private dashboard for a fenced rollback if needed."
                    if data.get("phase") == "succeeded"
                    else "A durable migration already owns this workload; the CLI cannot replace it."
                ),
                (
                    "Use the private dashboard to inspect the completed migration or approve its rollback."
                    if data.get("phase") == "succeeded"
                    else "Use the private dashboard to inspect the active migration."
                ),
                exit_code=EXIT_REFUSAL,
                authority=str(data["currentAuthority"]),
                retry_safe=True,
                data=data,
            )
        if not data.get("eligible"):
            return _error(
                "workload-move-preflight-blocked",
                "The migration is not eligible for an inert dashboard handoff draft.",
                "Resolve the listed preview blockers and retry.",
                exit_code=EXIT_REFUSAL,
                authority=str(data["currentAuthority"]),
                retry_safe=True,
                data=data,
            )
        try:
            draft = create_draft(repo, data, action="apply")
        except MigrationError:
            return _error(
                "workload-move-draft-unavailable",
                "The inert migration handoff draft could not be persisted.",
                "Check local Argus runtime permissions and retry; no authority was granted.",
                exit_code=EXIT_UNAVAILABLE,
                authority=str(data["currentAuthority"]),
                retry_safe=True,
                data=data,
            )
        result = {
            **data,
            "authority": "none",
            "draft": draft,
            "migrationId": None,
            "phase": "drafted",
            "nextAction": "Open the private dashboard, adopt this draft, and give step-up approval with the exact preview confirmation.",
        }
        result.pop("command", None)
        return _success("workload.move.apply-draft", **result)
    if action == "rollback":
        migration_id = data.get("migrationId")
        if not data.get("rollbackEligible") or not isinstance(migration_id, str):
            return _error(
                "workload-move-rollback-unavailable",
                "No rollback-eligible durable migration is active for this workload.",
                "Inspect workload move status and reconcile any indeterminate parent in the private dashboard.",
                exit_code=EXIT_REFUSAL,
                authority=str(data["currentAuthority"]),
                retry_safe=True,
                data=data,
            )
        try:
            draft = create_draft(
                repo, {**data, "eligible": True}, action="rollback", migration_id=migration_id
            )
        except MigrationError:
            return _error(
                "workload-move-draft-unavailable",
                "The inert rollback handoff draft could not be persisted.",
                "Check local Argus runtime permissions and retry; no authority was granted.",
                exit_code=EXIT_UNAVAILABLE,
                authority=str(data["currentAuthority"]),
                retry_safe=True,
                data=data,
            )
        result = {
            **data,
            "authority": "none",
            "draft": draft,
            "phase": "rollback-drafted",
            "nextAction": "Open the private dashboard, adopt this rollback draft, then give step-up approval with the exact rollback confirmation.",
        }
        result.pop("command", None)
        return _success("workload.move.rollback-draft", **result)
    return _error(
        "workload-move-command-invalid",
        "The workload move action is invalid.",
        "Run argus workload move --help.",
        exit_code=EXIT_INVOCATION,
        authority=str(data.get("currentAuthority", "unknown")),
        retry_safe=True,
        data=data,
    )


OPERATION_COLUMNS = """
    SELECT operation_id, workload_id, trust_domain, operation_type,
           state, created_at, started_at, finished_at, error_class,
           redacted_summary
    FROM operations
"""
MAX_OPERATION_LIMIT = 200


def query_operations(repo: Path, where: str, params: tuple[Any, ...]) -> list[dict[str, Any]] | dict[str, Any]:
    """Rows from the read-only ledger, or a typed error envelope."""
    ledger = operation_ledger_path(repo)
    if not ledger.is_file():
        return _error(
            "operation-ledger-unavailable",
            "The durable operation ledger is not available in this environment.",
            "Run this read-only command on oreochiserver or set ARGUS_OPERATIONS_DB.",
            exit_code=EXIT_UNAVAILABLE,
            retry_safe=True,
        )
    try:
        connection = sqlite3.connect(f"file:{ledger}?mode=ro", uri=True, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version != OPERATIONS_SCHEMA_VERSION:
                return _error(
                    "operation-ledger-version-unsupported",
                    "The operation ledger schema is incompatible with this CLI.",
                    "Run argus doctor --json and reconcile deployed/repository revisions.",
                    exit_code=EXIT_REFUSAL,
                )
            rows = connection.execute(OPERATION_COLUMNS + where, params).fetchall()
        finally:
            connection.close()
    except (sqlite3.Error, OSError):
        return _error(
            "operation-ledger-unavailable",
            "The durable operation ledger could not be read safely.",
            "Check the read-only ledger path and run argus doctor --json.",
            exit_code=EXIT_UNAVAILABLE,
        )
    return [{key: row[key] for key in row.keys()} for row in rows]


def operation_show(repo: Path, operation_id: str) -> dict[str, Any]:
    rows = query_operations(repo, "WHERE operation_id = ?", (operation_id,))
    if isinstance(rows, dict):
        return rows
    if not rows:
        return _error(
            "operation-not-found",
            "The requested operation is not present in the durable ledger.",
            "Run argus operation list to find recent operation IDs.",
            exit_code=EXIT_REFUSAL,
        )
    return _success("operation.show", operation=rows[0])


def operation_list(repo: Path, limit: int) -> dict[str, Any]:
    if not 1 <= limit <= MAX_OPERATION_LIMIT:
        return _error("limit-invalid", f"--limit must be between 1 and {MAX_OPERATION_LIMIT}.", f"Pass --limit between 1 and {MAX_OPERATION_LIMIT}.", exit_code=EXIT_INVOCATION)
    rows = query_operations(repo, "ORDER BY created_at DESC, operation_id DESC LIMIT ?", (limit,))
    if isinstance(rows, dict):
        return rows
    return _success("operation.list", operations=rows, shown=len(rows))


def default_runner(command: list[str], repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=repo,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )


def repository_revision(repo: Path, runner: Runner) -> str:
    result = runner(["git", "rev-parse", "HEAD"], repo)
    value = result.stdout.strip()
    return value if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", value) else "unavailable"


def doctor_command(repo: Path, runner: Runner) -> dict[str, Any]:
    audit = runner([sys.executable, str(repo / "scripts" / "argus-doctor"), "--json"], repo)
    try:
        audit_payload = json.loads(audit.stdout)
    except (json.JSONDecodeError, TypeError):
        return _error(
            "doctor-audit-unavailable",
            "The deterministic security audit did not return valid JSON.",
            "Run ./scripts/argus-doctor --json from the reviewed checkout.",
            exit_code=EXIT_UNAVAILABLE,
        )
    if not isinstance(audit_payload, dict):
        return _error(
            "doctor-audit-unavailable",
            "The deterministic security audit returned the wrong JSON shape.",
            "Run ./scripts/argus-doctor --json from the reviewed checkout.",
            exit_code=EXIT_UNAVAILABLE,
        )
    if audit.returncode != 0 or audit_payload.get("ok") is not True:
        checks = audit_payload.get("checks")
        failed = [
            check["message"]
            for check in (checks if isinstance(checks, list) else [])
            if isinstance(check, dict) and check.get("ok") is not True and isinstance(check.get("message"), str)
        ]
        return _error(
            "doctor-audit-failed",
            "Deterministic security checks failed: " + ("; ".join(failed) if failed else "no check was named") + ".",
            "Fix the named check (details: ./scripts/argus-doctor --json) before mutation.",
            exit_code=EXIT_REFUSAL,
            data={"failedChecks": failed},
        )
    try:
        boundary = load_json(repo, "config/core-boundary-policy.json")
    except (FileNotFoundError, PermissionError, UnicodeError, OSError, DuplicateJsonKey, json.JSONDecodeError, RecursionError, ValueError) as exc:
        return config_error("core-boundary-policy", exc)
    if not isinstance(boundary, dict):
        return _error(
            "core-boundary-policy-invalid",
            "The deterministic core boundary policy has the wrong shape.",
            "Validate config/core-boundary-policy.json and rerun argus doctor.",
            exit_code=EXIT_REFUSAL,
        )
    revision = repository_revision(repo, runner)
    ledger_version = deployed_ledger_version(repo)
    discovery_version = deployed_discovery_version(repo)
    if "unavailable" in (ledger_version, discovery_version):
        compatibility = "unverified"
    elif ledger_version == OPERATIONS_SCHEMA_VERSION and discovery_version in {PREVIOUS_REPOSITORY_VERSION, REPOSITORY_VERSION}:
        compatibility = "compatible"
    else:
        compatibility = "incompatible"
    m1_drift = argus_cli_m1.drift_status(repo)
    if compatibility == "incompatible":
        next_action = "Reconcile the deployed and repository revisions before any mutation."
    elif m1_drift.get("state") == "drift":
        next_action = "Run sudo argus m1 sync on the server to preview the M1 convergence plan."
    else:
        next_action = "Run argus status for current health; use argus estate coverage before any move."
    refresh = status_summary(repo)
    return _success(
        "doctor",
        argusRevision=revision,
        deployedRevision=revision if is_server_checkout(repo) else "unavailable",
        operationLedgerSchema={"supported": OPERATIONS_SCHEMA_VERSION, "deployed": ledger_version},
        discoveryRepositorySchema={"supported": REPOSITORY_VERSION, "deployed": discovery_version},
        collectorProtocol={"supported": CURRENT_PROTOCOL_VERSION},
        coreBoundary={
            "policyVersion": boundary.get("policyVersion"),
            "auditVersion": boundary.get("auditVersion"),
            "result": "pass",
        },
        m1Drift=m1_drift,
        lastCompletedCollection=(
            {key: refresh.get(key) for key in ("runId", "state", "finishedAt")}
            if refresh.get("state") in {"completed", "partial"}
            else None
        ),
        compatibility=compatibility,
        nextAction=next_action,
    )


def deployed_ledger_version(repo: Path) -> int | str:
    path = operation_ledger_path(repo)
    if not path.is_file():
        return "unavailable"
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            return int(connection.execute("PRAGMA user_version").fetchone()[0])
        finally:
            connection.close()
    except (sqlite3.Error, OSError):
        return "unavailable"


def observations_db_path(repo: Path) -> Path:
    return Path(os.environ.get("ARGUS_OBSERVATIONS_DB", repo / "runtime" / "argus" / "observations.sqlite3"))


def deployed_discovery_version(repo: Path) -> int | str:
    path = observations_db_path(repo)
    if not path.is_file():
        return "unavailable"
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            row = connection.execute("SELECT value FROM metadata WHERE key='repository_version'").fetchone()
        finally:
            connection.close()
        return int(row[0])
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return "unavailable"


def check_command(repo: Path, runner: Runner) -> dict[str, Any]:
    result = runner([sys.executable, str(repo / "scripts" / "argus-check")], repo)
    output = result.stdout or ""
    output_digest = "sha256:" + hashlib.sha256(output.encode()).hexdigest()
    if result.returncode in {-2, -15, 130, 143}:
        return _error(
            "repository-check-interrupted",
            "The canonical repository check was interrupted and its result is indeterminate.",
            "Rerun argus check from a clean checkout; do not treat partial output as evidence.",
            exit_code=EXIT_INDETERMINATE,
            evidence_id=output_digest,
        )
    if result.returncode != 0:
        return _error(
            "repository-check-failed",
            "The canonical repository check failed.",
            "Run ./scripts/argus-check, fix the first named failure, and retry.",
            exit_code=EXIT_INTERNAL,
            evidence_id=output_digest,
        )
    return _success(
        "check",
        result="pass",
        outputDigest=output_digest,
        argusRevision=repository_revision(repo, runner),
        nextAction="Review the sanitized diff before opening or updating the PR.",
    )


def keys_command(args: argparse.Namespace) -> dict[str, Any]:
    tty = argus_cli_op.open_tty()
    try:
        login = argus_totp.enroll(login=args.operator, rotate=args.rotate, tty=tty, euid=os.geteuid(), stdin_is_tty=sys.stdin.isatty())
    except argus_totp.EnrollRefused as exc:
        return _error(exc.code, exc.message, "Run as root on the server from an interactive terminal; nothing was written.", exit_code=EXIT_REFUSAL)
    finally:
        if tty is not None:
            tty.close()
    return _success("keys.totp-enroll", operator=login, enrolled=True)


def retire_command(repo: Path, args: argparse.Namespace, runner: Runner) -> dict[str, Any]:
    try:
        plan = retire(repo, args.workload_id, dry_run=args.dry_run, reason=args.reason, runner=quiet_runner if runner is default_runner else runner)
    except RetireError as exc:
        return _error(exc.code, exc.message, exc.next_action, exit_code=EXIT_REFUSAL)
    return _success("workload.retire", **{k: v for k, v in plan.items() if k != "command"})


def description(
    purpose: str,
    privilege: str,
    prerequisites: str,
    side_effects: str,
    output: str,
    example: str,
    recovery: str,
    source: str = "reviewed Argus configuration and local evidence only",
) -> str:
    return (
        f"{purpose}\n\nPrivilege: {privilege}.\nPrerequisites: {prerequisites}.\n"
        f"Side effects: {side_effects}.\nSource: {source}.\n"
        f"Output: {output}.\nExample: {example}\nRecovery: {recovery}."
    )


def leaf(parent: argparse._SubParsersAction[Any], name: str, *, help_text: str, contract: str) -> argparse.ArgumentParser:
    parser = parent.add_parser(
        name,
        help=help_text,
        description=contract,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--json", action="store_true", dest="command_json", help="emit canonical JSON")
    return parser


def build_parser() -> argparse.ArgumentParser:
    parser = ArgusArgumentParser(
        prog="argus",
        description="Private deterministic Argus operator commands.",
        epilog=(
            "Exit classes: 0 success; 1 internal or check failure; 2 invalid invocation; "
            "3 safe refusal, failed precondition, or degraded health report; "
            "4 unavailable or transient (evidence missing or unreadable); 5 indeterminate, recovery required."
        ),
    )
    parser.add_argument("--json", action="store_true", help="emit canonical JSON")
    commands = parser.add_subparsers(dest="command", required=True, metavar="<command>", parser_class=ArgusArgumentParser)

    dashboard = commands.add_parser("dashboard", help="private dashboard information")
    dashboard_sub = dashboard.add_subparsers(dest="dashboard_command", required=True, parser_class=ArgusArgumentParser)
    leaf(
        dashboard_sub,
        "url",
        help_text="print the configured private dashboard URL",
        contract=description(
            "Print the reviewed configured tailnet dashboard URL; never infer live state.",
            "unprivileged, read-only",
            "reviewed config/routes.json with Funnel recorded disabled",
            "none",
            "configured URL and unverified effective-state label",
            "argus dashboard url --json",
            "verify Tailscale Serve and Funnel on oreochiserver, then update routes through a reviewed PR",
        ),
    )

    estate = commands.add_parser("estate", help="configured-estate status and coverage")
    estate_sub = estate.add_subparsers(dest="estate_command", required=True, parser_class=ArgusArgumentParser)
    for action, help_text, purpose, privilege, side_effects, output, recovery in (
        (
            "status",
            "summarize configured-estate coverage and the next action",
            "Summarize configured-estate coverage, blockers and last refresh without claiming missing sources.",
            "unprivileged, read-only",
            "none",
            "coverage summary, blockers, last refresh, and exact next action",
            "run argus estate coverage for the per-source table",
        ),
        (
            "coverage",
            "show per-source configured-estate coverage",
            "Show the status summary plus the per-source reconciliation table from the last completed collection.",
            "unprivileged, read-only",
            "none",
            "status summary, per-source reconciliation rows, and exact next action",
            "complete the named collector gate, then run argus estate refresh",
        ),
        (
            "refresh",
            "queue an inert configured-estate refresh request",
            "Queue an inert configured-estate refresh request for the collection coordinator.",
            "local refresh request",
            "queues an inert request; it cannot change workload authority",
            "queued request, current coverage summary, and next action",
            "run argus estate status to follow the request",
        ),
    ):
        leaf(
            estate_sub,
            action,
            help_text=help_text,
            contract=description(purpose, privilege, "reviewed workload registry", side_effects, output, f"argus estate {action} --json", recovery),
        )

    workload = commands.add_parser("workload", help="canonical workload information and moves")
    workload_sub = workload.add_subparsers(dest="workload_command", required=True, parser_class=ArgusArgumentParser)
    leaf(
        workload_sub,
        "list",
        help_text="list canonical workloads",
        contract=description("List canonical workloads.", "unprivileged, read-only", "reviewed registry", "none", "sanitized workload summaries", "argus workload list --json", "validate the registry"),
    )
    show = leaf(
        workload_sub,
        "show",
        help_text="show one canonical workload",
        contract=description("Show one canonical workload.", "unprivileged, read-only", "exact workload ID", "none", "sanitized identity and capability summary", "argus workload show nodens-staging --json", "run argus workload list"),
    )
    show.add_argument("workload_id")
    retire_parser = leaf(
        workload_sub,
        "retire",
        help_text="generate a reviewed PR that retires a workload",
        contract=description("Remove a workload from reviewed config and open a PR with a teardown runbook.", "local repository write and GitHub PR", "clean checkout, gh login, exact workload ID", "edits config and opens a PR; never touches the server", "branch, PR URL, remaining references and runbook", "argus workload retire nodens-staging --dry-run --json", "inspect the printed plan; fix and rerun", "reviewed Argus configuration and tracked files in this checkout"),
    )
    retire_parser.add_argument("workload_id")
    retire_parser.add_argument("--dry-run", action="store_true", help="preview only: print the plan; write nothing")
    retire_parser.add_argument("--reason", default="Operator-approved retirement; record the reason and backup evidence before merge.")
    move = workload_sub.add_parser("move", help="preview and control reviewed workload moves")
    move_sub = move.add_subparsers(dest="move_command", required=True, parser_class=ArgusArgumentParser)
    for action in ("preview", "preflight", "status", "apply", "rollback"):
        drafts = action in {"apply", "rollback"}
        privilege = (
            "local draft write only with exact confirmation; authority is granted only in the private dashboard"
            if drafts
            else "unprivileged, read-only" if action == "preview" else "server read-only"
        )
        item = leaf(
            move_sub,
            action,
            help_text=f"{action} a reviewed workload move",
            contract=description(
                f"{action.title()} a typed workload move; unavailable kernels fail closed.",
                privilege,
                "exact workload ID, fresh coverage, and approved migration kernel",
                "writes an inert local handoff draft for the private dashboard; no server change" if drafts else "none",
                "authority, phase, blockers, retry safety, and recovery",
                f"argus workload move {action} nodens-staging"
                + (" --confirm nodens-staging" if drafts else "")
                + " --json",
                "run the matching status and preview commands; never use milestone scripts as a substitute",
                "reviewed configuration, local evidence, and the durable migration ledger (read-only)",
            ),
        )
        item.add_argument("workload_id")
        if action in {"apply", "rollback"}:
            item.add_argument("--confirm", default="", help="confirm with the exact workload ID")

    operation = commands.add_parser("operation", help="durable operation status")
    operation_sub = operation.add_subparsers(dest="operation_command", required=True, parser_class=ArgusArgumentParser)
    item = leaf(
        operation_sub,
        "show",
        help_text="show a durable operation",
        contract=description(
            "Show a durable operation without guessing current authority.",
            "server read-only",
            "exact operation ID and compatible durable ledger",
            "none",
            "state, authority, retry safety, and typed recovery",
            "argus operation show 00000000-0000-0000-0000-000000000000 --json",
            "inspect operation state and follow only its typed runbook",
            "the durable operation ledger, opened read-only",
        ),
    )
    item.add_argument("operation_id")
    argus_cli_resolve.register(operation_sub, leaf, description)
    item = leaf(
        operation_sub,
        "list",
        help_text="list recent durable operations, newest first",
        contract=description(
            "List the most recent durable operations across workloads, newest first.",
            "server read-only",
            "compatible durable ledger",
            "none",
            "operation ID, workload, type, state and timestamps per row",
            "argus operation list --limit 5 --json",
            "pass an operation ID to argus operation show for its full record",
            "the durable operation ledger, opened read-only",
        ),
    )
    item.add_argument("--limit", type=int, default=20, help=f"operations to show (1-{MAX_OPERATION_LIMIT}, default 20)")

    argus_cli_op.register(commands, workload_sub, leaf, description)
    keys = commands.add_parser("keys", help="operator credential management")
    keys_sub = keys.add_subparsers(dest="keys_command", required=True, parser_class=ArgusArgumentParser)
    enroll_parser = leaf(
        keys_sub,
        "totp-enroll",
        help_text="enrol an operator authenticator (TOTP) and recovery codes",
        contract=description("Enrol or rotate one operator's TOTP second factor.", "root on the server, interactive terminal only", "enabled owner in /etc/argus/operators.json and an authenticator app on a device other than the one holding the bootstrap token", "writes /etc/argus/operator-totp.json (0600) after one valid code; shows the otpauth URI and 10 single-use recovery codes once on the terminal", "operator login and enrolled flag; secrets are never printed to stdout", "sudo argus keys totp-enroll --operator owner@example.com", "rerun with --rotate to replace a lost secret; nothing is written unless a code verifies", "operator records under /etc/argus on the server"),
    )
    enroll_parser.add_argument("--operator", default="", help="tailnet login; optional when exactly one owner is enabled")
    enroll_parser.add_argument("--rotate", action="store_true", help="replace an existing enrolment")
    leaf(
        commands,
        "doctor",
        help_text="report safe revision and protocol compatibility",
        contract=description("Report safe Argus compatibility state.", "unprivileged, read-only", "reviewed checkout", "none", "revision/schema/protocol summary without topology or credentials", "argus doctor --json", "follow the exact nextAction and reconcile versions before mutation"),
    )
    leaf(
        commands,
        "check",
        help_text="run the canonical repository validation",
        contract=description("Run the canonical deterministic repository validation.", "unprivileged, read-only", "supported Python and complete Git clone", "regenerates ignored local validation artifacts only", "pass/fail and sanitized output digest", "argus check --json", "run ./scripts/argus-check and fix its first named failure"),
    )

    argus_release.register(commands, leaf, description, ArgusArgumentParser)
    argus_cli_m1.register(commands, leaf, description, ArgusArgumentParser)
    argus_cli_alerts.register(commands, leaf, description, ArgusArgumentParser)
    argus_cli_status.register(commands, leaf, description)

    # Deprecated aliases: added without help= so they stay out of the help listing.
    legacy_workloads = commands.add_parser("workloads")
    legacy_workloads.add_argument("--json", action="store_true", dest="command_json")
    legacy_health = commands.add_parser("health")
    legacy_health.add_argument("--json", action="store_true", dest="command_json")
    legacy_plan = commands.add_parser("migration-plan")
    legacy_plan.add_argument("workload_id")
    legacy_plan.add_argument("--json", action="store_true", dest="command_json")
    return parser


def validate_id(value: str, *, operation: bool = False) -> bool:
    return bool((OPERATION_ID if operation else SAFE_ID).fullmatch(value))


def workload_aliases(repo: Path) -> dict[str, str]:
    """Reviewed CLI alias -> canonical workload ID; empty when the registry is unreadable, and an exact ID always wins."""
    try:
        items = load_json(repo, "config/workloads.json")["workloads"]
        ids = {item["id"] for item in items}
        return {alias: item["id"] for item in items for alias in item.get("aliases", []) if isinstance(alias, str) and alias not in ids}
    except (OSError, UnicodeError, DuplicateJsonKey, json.JSONDecodeError, RecursionError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def resolve_workload_aliases(args: argparse.Namespace, repo: Path, stderr: TextIO) -> None:
    """Swap an alias for its canonical ID before dispatch; destructive retire keeps exact IDs only."""
    if args.command == "workload" and getattr(args, "workload_command", None) == "retire":
        return
    aliases = workload_aliases(repo)
    quiet = args.json or getattr(args, "command_json", False)
    for name in ("workload_id", "staging_id", "production_id"):
        value = getattr(args, name, None)
        if isinstance(value, str) and value in aliases:
            setattr(args, name, aliases[value])
            if not quiet:
                print(f"{value} -> {aliases[value]}", file=stderr)


def dispatch(args: argparse.Namespace, repo: Path, runner: Runner) -> tuple[dict[str, Any], str]:
    deprecation = ""
    command = args.command
    if command == "workloads":
        command = "workload"
        args.workload_command = "list"
        deprecation = "argus workloads is deprecated; use argus workload list"
    elif command == "health":
        command = "estate"
        args.estate_command = "status"
        deprecation = "argus health is deprecated; use argus estate status"
    elif command == "migration-plan":
        command = "workload"
        args.workload_command = "move"
        args.move_command = "preview"
        deprecation = "argus migration-plan is deprecated; use argus workload move preview"
    if command == "dashboard":
        result = dashboard_url(repo)
    elif command == "estate":
        result = estate_command(repo, args.estate_command)
    elif command == "workload" and args.workload_command == "list":
        result = workload_list(repo)
    elif command == "workload" and args.workload_command == "show":
        result = workload_show(repo, args.workload_id) if validate_id(args.workload_id) else _error("workload-id-invalid", "The workload ID is invalid.", "Run argus workload list.", exit_code=EXIT_INVOCATION)
    elif command == "workload" and args.workload_command == "retire":
        result = retire_command(repo, args, runner) if validate_id(args.workload_id) else _error("workload-id-invalid", "The workload ID is invalid.", "Run argus workload list.", exit_code=EXIT_INVOCATION)
    elif command == "workload" and args.workload_command == "move":
        result = move_command(repo, args.move_command, args.workload_id, getattr(args, "confirm", "")) if validate_id(args.workload_id) else _error("workload-id-invalid", "The workload ID is invalid.", "Run argus workload list.", exit_code=EXIT_INVOCATION)
    elif command == "operation" and args.operation_command == "show":
        result = operation_show(repo, args.operation_id) if validate_id(args.operation_id, operation=True) else _error("operation-id-invalid", "The operation ID is invalid.", "Use the exact UUID from the initiating command.", exit_code=EXIT_INVOCATION)
    elif command == "operation" and args.operation_command == "resolve":
        result = (
            argus_cli_resolve.resolve_command(operation_ledger_path(repo), args.operation_id, args.outcome, args.reason, args.confirm, error=_error, success=_success)
            if validate_id(args.operation_id, operation=True)
            else _error("operation-id-invalid", "The operation ID is invalid.", "Use the exact UUID from the initiating command.", exit_code=EXIT_INVOCATION)
        )
    elif command == "operation" and args.operation_command == "list":
        result = operation_list(repo, args.limit)
    elif command == "op" or (command == "workload" and args.workload_command in argus_cli_op.SHORTCUTS):
        result = argus_cli_op.execute(args, repo, sys.modules[__name__])
    elif command == "keys":
        result = keys_command(args)
    elif command in {"release", "promote"}:
        result = argus_release.dispatch(args, repo, runner, _error, _success)
    elif command == "doctor":
        result = doctor_command(repo, runner)
    elif command == "check":
        result = check_command(repo, runner)
    elif command == "m1":
        result = argus_cli_m1.dispatch(args, repo, error=_error, success=_success)
    elif command == "status":
        result = argus_cli_status.status_command(repo, sys.modules[__name__], runner)
    elif command in {"smoke", "backup", "alerts"}:
        result = argus_cli_alerts.dispatch(args, repo, error=_error, success=_success)
    else:  # pragma: no cover - argparse owns the grammar.
        result = _error("command-unsupported", "The command is unsupported.", "Run argus --help.", exit_code=EXIT_INVOCATION)
    if deprecation and result.get("ok"):
        result["data"]["deprecation"] = deprecation
    return result, deprecation


def render_human(result: dict[str, Any], stdout: TextIO, stderr: TextIO, deprecation: str) -> None:
    if deprecation:
        print(f"DEPRECATED {deprecation}", file=stderr)
    if not result["ok"]:
        error = result["error"]
        print(f"ERROR {error['code']}: {error['message']}", file=stderr)
        print(f"AUTHORITY {error['authority']} RETRY_SAFE {str(error['retrySafe']).lower()}", file=stderr)
        data = result.get("data")
        if isinstance(data, dict) and data.get("command") in {"smoke.status", "backup.freshness", "alerts", "status"}:
            # Degraded health reports still carry the full report the operator needs to act on.
            if not argus_cli_format.render(data, stdout):
                print(json.dumps(data, indent=2, sort_keys=True), file=stdout)
        if isinstance(data, dict) and str(data.get("command", "")).startswith("workload.move."):
            print(
                f"MIGRATION_ID {data.get('migrationId') or 'none'} PHASE {data.get('phase', 'unknown')}",
                file=stderr,
            )
            print(f"STATUS {data.get('statusCommand', 'unavailable')}", file=stderr)
            print(f"RECOVERY {data.get('recoveryCommand', 'unavailable')}", file=stderr)
        print(f"NEXT {error['nextAction']}", file=stderr)
        return
    data = result["data"]
    command = data["command"]
    if command == "dashboard.url":
        print(f"CONFIGURED_URL {data['url']}", file=stdout)
        print(f"EFFECTIVE_STATE {data['effectiveState']}", file=stdout)
    elif command.startswith("m1."):
        argus_cli_m1.render(data, stdout)
    elif argus_cli_format.render(data, stdout):
        pass
    elif data.get("dryRun") and ("diff" in data or "runbook" in data):
        # release dry-runs carry a diff; workload retire dry-runs carry the teardown runbook
        print(data.get("diff") or data["runbook"], end="", file=stdout)
    else:
        print(json.dumps(data, indent=2, sort_keys=True), file=stdout)


def run(
    argv: list[str],
    *,
    repo: Path,
    stdout: TextIO,
    stderr: TextIO,
    command_runner: Runner = default_runner,
) -> int:
    json_output = "--json" in argv
    try:
        args = build_parser().parse_args(argv)
    except CliInvocationError as exc:
        reason = "".join(character for character in str(exc) if character.isprintable())
        result = _error(
            "invalid-invocation",
            f"The command arguments are invalid: {reason}",
            "Run argus --help or the selected noun/verb --help.",
            exit_code=EXIT_INVOCATION,
        )
        if json_output:
            print(json.dumps({key: value for key, value in result.items() if key != "exitCode"}, sort_keys=True, separators=(",", ":")), file=stdout)
        else:
            render_human(result, stdout, stderr, "")
        return EXIT_INVOCATION
    json_output = args.json or getattr(args, "command_json", False)
    try:
        resolve_workload_aliases(args, repo, stderr)
        result, deprecation = dispatch(args, repo, command_runner)
    except Exception as exc:
        # Frames only: the exception message can carry private payloads.
        frames = [f"{Path(frame.filename).name}:{frame.lineno} in {frame.name}" for frame in traceback.extract_tb(exc.__traceback__)]
        print(f"TRACE {type(exc).__name__}", file=stderr)
        for frame in frames:
            print(f"TRACE   at {frame}", file=stderr)
        evidence_id = "sha256:" + hashlib.sha256("\n".join([type(exc).__name__, *frames]).encode("utf-8")).hexdigest()
        result = _error(
            "internal-error",
            "The command failed without a safe typed result.",
            "Report the evidenceId, the TRACE lines printed on stderr and git rev-parse HEAD; do not include private payloads.",
            exit_code=EXIT_INTERNAL,
            evidence_id=evidence_id,
        )
        deprecation = ""
    if json_output:
        print(json.dumps({key: value for key, value in result.items() if key != "exitCode"}, sort_keys=True, separators=(",", ":")), file=stdout)
    else:
        render_human(result, stdout, stderr, deprecation)
    return 0 if result["ok"] else int(result["exitCode"])


def main(argv: list[str] | None = None) -> int:
    override = os.environ.get("ARGUS_ROOT")
    repo = Path(override).expanduser().resolve() if override else Path(__file__).resolve().parents[1]
    return run(list(sys.argv[1:] if argv is None else argv), repo=repo, stdout=sys.stdout, stderr=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
