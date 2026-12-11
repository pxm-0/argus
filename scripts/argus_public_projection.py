"""D035: publish the Argus dashboard, view-only, with a sanitised copy of its state.

The public route serves the real dashboard files next to two generated data files:
`dashboard-state.json` and `metrics.json`. Both are built field by field from an
allowlist, never by copying whole objects, and a disclosure scanner checks them,
raw and decoded, before anything is published. A refused build publishes nothing
and keeps the current artifact. Nothing here talks to the network.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import html
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class ShowcaseError(ValueError):
    """The input or output is unsafe; nothing is published."""


# Dashboard files copied as they are: code and icons from the reviewed generator, no runtime data.
UI_FILES = (
    "index.html", "app.js", "style.css", "favicon.svg", "favicon-16.png", "favicon-32.png",
    "apple-touch-icon.png", "icon-192.png", "icon-512.png", "icon-maskable-512.png", "manifest.webmanifest",
)
DATA_FILES = ("dashboard-state.json", "metrics.json")
ARTIFACT_FILES = UI_FILES + DATA_FILES
KEEP_ARTIFACTS = 5
STALE_SECONDS = 30 * 60
ROUND_SECONDS = 60
MAX_TEXT = 200

DENIED_PATTERNS = (
    re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    re.compile(r"(?<![\w:])(?=[0-9a-f:]*[a-f])(?:[0-9a-f]{1,4}:){2,7}[0-9a-f]{1,4}(?![\w:])|[0-9a-f]{0,4}::[0-9a-f]{0,4}", re.I),
    re.compile(r"[\w-]\.(?:ts\.net|internal|local|lan|home\.arpa|cfargotunnel\.com)\b", re.I),
    re.compile(r"\b(?:(?:[a-z0-9-]+\.)+[a-z]{2,}|localhost):\d{2,5}\b", re.I),
    re.compile(r"(?:^|[^\w<])/(?:[\w.-]+/)+"),
    re.compile(r"(?:^|[\s\"'=])/(?:srv|home|etc|var|opt|root|run|tmp|usr|mnt)\b"),
    re.compile(r"\b(?:https?|wss?|ssh|file)://", re.I),
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    re.compile(r"\b(?:localhost|docker\.sock|tailscale0)\b", re.I),
    re.compile(r"\b(?:sk|ghp|gho|glpat|xox[abp])[-_][A-Za-z0-9_-]{8,}", re.I),
    re.compile(r"-----BEGIN [A-Z ]+-----"),
)
BASE64_RUN = re.compile(r"[A-Za-z0-9+/_-]{24,}={0,2}")
PERCENT_RUN = re.compile(r"(?:%[0-9A-Fa-f]{2})+")
SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
SAFE_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$")


def repo_root() -> Path:
    override = os.environ.get("ARGUS_ROOT")
    return Path(override).expanduser().resolve() if override else Path(__file__).resolve().parents[1]


# Field helpers: each returns a safe value or a neutral default, never the raw input.

def _id(value: Any) -> str:
    return value if isinstance(value, str) and SAFE_ID.match(value) else ""


def _enum(value: Any, allowed: set[str], default: str) -> str:
    return value if isinstance(value, str) and value in allowed else default


def _word(value: Any) -> str:
    """A short state word such as `tailnet` or `migrated`."""
    return value if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,40}", value) else ""


def _text(value: Any) -> str:
    """Human text (names, descriptions); dropped when it looks private."""
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT:
        return ""
    return "" if any(pattern.search(value) for pattern in DENIED_PATTERNS) else value.strip()


def _time(value: Any) -> str:
    return value if isinstance(value, str) and SAFE_TIME.match(value) else ""


def _bool(value: Any) -> bool:
    return value is True


def _number(value: Any) -> float | int | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def public_hostnames(exposure: dict[str, Any]) -> set[str]:
    rows = exposure.get("providers", {}).get("cloudflare", {}).get("publicAllowlist", [])
    return {str(name) for row in rows if isinstance(row, dict) for name in row.get("hostnames", [])}


def health_alerts(alerts: Any, now: float) -> tuple[dict[str, str] | None, list[dict[str, Any]], str]:
    """Workload -> severity of its `health:` alert, plus sanitised alert rows. None when the evaluator is silent or stale."""
    if not isinstance(alerts, dict) or not isinstance(alerts.get("alerts"), list):
        return None, [], ""
    generated = _time(alerts.get("generatedAt"))
    try:
        stamp = datetime.fromisoformat(generated.replace("Z", "+00:00")).timestamp() if generated else None
    except ValueError:
        stamp = None
    if stamp is None or now - stamp > STALE_SECONDS or stamp > now + 300:
        return None, [], ""
    health: dict[str, str] = {}
    rows = []
    for row in alerts["alerts"]:
        if not isinstance(row, dict):
            continue
        kind, _, subject = str(row.get("id", "")).partition(":")
        severity = _enum(row.get("severity"), {"page", "warn", "info"}, "warn")
        if kind == "health" and _id(subject):
            health[subject] = severity
        # Only the alert kind is public: subjects can be mount points, unit or container names.
        rows.append({"id": _word(kind) or "alert", "severity": severity, "since": _time(row.get("since"))})
    return health, rows, generated


def sanitise_workload(item: dict[str, Any], health: dict[str, str] | None, public: set[str], observed_at: str = "") -> dict[str, Any]:
    workload = _id(item.get("id"))
    access = item.get("access") or {}
    routes = item.get("routes") or {}
    cloudflare = routes.get("cloudflare") or {}
    hostname = cloudflare.get("hostname")
    public_mode = cloudflare.get("mode") == "public" and hostname in public
    observed = health is not None and _bool((item.get("health") or {}).get("enabled"))
    last_event = item.get("lastAuditEvent") or {}
    return {
        "id": workload,
        "name": _text(item.get("name")) or workload,
        "description": _text(item.get("description")),
        "kind": _word(item.get("kind")),
        "lifecycle": _word(item.get("lifecycle")),
        "promotesTo": _id(item.get("promotesTo")),
        "access": {"desired": _word(access.get("desired")), "effective": _word(access.get("effective"))},
        "privacy": {"privacy": _word((item.get("privacy") or {}).get("privacy"))},
        "routes": {
            "cloudflare": {"enabled": public_mode, "mode": "public" if public_mode else "disabled", "hostname": hostname if public_mode else ""},
            "tailnet": {"enabled": _bool((routes.get("tailnet") or {}).get("enabled"))},
        },
        # Health comes from the alert evaluator's probes: ok unless the workload has an open health alert.
        "health": {"enabled": observed, "ok": (workload not in health) if observed and health is not None else None, "lastObservedAt": observed_at if observed else ""},
        "backup": {"status": _word((item.get("backup") or {}).get("status"))},
        "migration": {"status": _word((item.get("migration") or {}).get("status"))},
        "actions": {},
        "lastAuditEvent": {
            "timestamp": _time(last_event.get("timestamp")),
            "action": _word(last_event.get("action")),
            "result": _word(last_event.get("result")),
        } if last_event else {},
    }


TOPOLOGY_NODE_WORDS = ("kind", "admission", "classificationStatus", "controlMode", "declaredAccess", "effectiveAccess", "realm", "stage", "trustDomain", "zone")


def sanitise_topology(topology: Any, agents: dict[str, bool] | None = None) -> dict[str, Any]:
    if not isinstance(topology, dict):
        return {"schemaVersion": 1, "readOnly": True, "nodes": [], "edges": [], "domains": [], "summary": {}}
    nodes = []
    for node in topology.get("nodes", []):
        if not isinstance(node, dict) or not _id(node.get("id")):
            continue
        clean = {"id": _id(node["id"]), **{key: _word(node.get(key)) for key in TOPOLOGY_NODE_WORDS if key in node}}
        # The host's label is its machine name; workloads and domains keep theirs.
        clean["label"] = "Host" if node.get("kind") == "host" else (_text(node.get("label")) or clean["id"])
        clean["drift"] = _bool(node.get("drift"))
        if node.get("kind") == "workload" and agents is not None:
            clean["agentAvailable"] = agents.get(clean.get("trustDomain", ""), False)
        nodes.append(clean)
    edges = [
        {"source": _id(edge.get("source")), "target": _id(edge.get("target")), "meaning": _word(edge.get("meaning"))}
        for edge in topology.get("edges", [])
        if isinstance(edge, dict) and _id(edge.get("source")) and _id(edge.get("target"))
    ]
    domains = [
        {
            "id": _id(domain.get("id")),
            "kind": _word(domain.get("kind")),
            "role": _word(domain.get("role")) or None,
            "state": _word(domain.get("state")),
            "workloadIds": [_id(item) for item in domain.get("workloadIds", []) if _id(item)],
        }
        for domain in topology.get("domains", [])
        if isinstance(domain, dict) and _id(domain.get("id"))
    ]
    summary = topology.get("summary") or {}
    return {
        "schemaVersion": 1,
        "readOnly": True,
        "nodes": nodes,
        "edges": edges,
        "domains": domains,
        "edgeMeanings": [_word(item) for item in topology.get("edgeMeanings", []) if _word(item)],
        "summary": {
            **{key: _number(summary.get(key)) for key in ("accessDrift", "knownResources", "unresolvedClassifications") if _number(summary.get(key)) is not None},
            **({"domainAgentsAvailable": sum(agents.values())} if agents is not None else {}),
        },
    }


def sanitise_reconciliation(value: Any) -> dict[str, Any]:
    value = value if isinstance(value, dict) else {}
    coverage = value.get("coverage") or {}
    return {
        "schemaVersion": 1,
        "status": _word(value.get("status")) or "empty",
        "observationState": _word(value.get("observationState")),
        "safeToMoveWorkloads": False,
        "mutationAuthority": "none",
        "coverage": {
            "status": _word(coverage.get("status")),
            "configuredSources": _number(coverage.get("configuredSources")) or 0,
            "freshSources": _number(coverage.get("freshSources")) or 0,
        },
        "blockers": [{"code": _word(item.get("code"))} for item in value.get("blockers", []) if isinstance(item, dict) and _word(item.get("code"))],
    }


def agent_presence(topology: Any, socket_root: Path) -> dict[str, bool]:
    """Whether each trust domain's agent socket exists. Display only: the API still checks ownership before use."""
    domains = {_word(node.get("trustDomain")) for node in (topology or {}).get("nodes", []) if isinstance(node, dict) and node.get("kind") == "workload"}
    presence = {}
    for domain in sorted(item for item in domains if item):
        try:
            presence[domain] = stat.S_ISSOCK((socket_root / domain / "agent.sock").stat().st_mode)
        except OSError:
            presence[domain] = False
    return presence


def sanitise_state(state: dict[str, Any], alerts: Any, public: set[str], now: float, agents: dict[str, bool] | None = None) -> dict[str, Any]:
    health, alert_rows, observed_at = health_alerts(alerts, now)
    events = [
        {"timestamp": _time(event.get("timestamp")), "workloadId": _id(event.get("workloadId")), "action": _word(event.get("action")), "result": _word(event.get("result"))}
        for event in state.get("events", [])[-20:]
        if isinstance(event, dict)
    ]
    providers = (state.get("exposure") or {}).get("providers", {})
    cloudflare = providers.get("cloudflare", {})
    tailscale = providers.get("tailscale", {})
    allowlist = [
        {"workloadId": _id(row.get("workloadId")), "hostnames": [name for name in row.get("hostnames", []) if name in public]}
        for row in cloudflare.get("publicAllowlist", [])
        if isinstance(row, dict) and _id(row.get("workloadId"))
    ]
    stamp = int(now) - int(now) % ROUND_SECONDS
    return {
        "generatedAt": datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "publicView": True,
        "workloads": [sanitise_workload(item, health, public, observed_at) for item in state.get("workloads", []) if isinstance(item, dict) and _id(item.get("id"))],
        "privacyStates": [_word(item) for item in state.get("privacyStates", []) if _word(item)],
        "accessStates": [_word(item) for item in state.get("accessStates", []) if _word(item)],
        "routes": {"dashboard": {"public": True}, "api": {"public": False}},
        "exposure": {
            "defaultProvider": _word((state.get("exposure") or {}).get("defaultProvider")),
            "providers": {
                "cloudflare": {"enabled": _bool(cloudflare.get("enabled")), "allowQuickTunnels": False, "publicAllowlist": allowlist},
                "tailscale": {"enabled": _bool(tailscale.get("enabled")), "funnel": {"observedEnabled": _bool((tailscale.get("funnel") or {}).get("observedEnabled"))}},
            },
        },
        "monitoring": {"enabled": True, "refreshSeconds": 60},
        "events": events,
        "alerts": {"available": health is not None, "alerts": alert_rows},
        "reconciliation": sanitise_reconciliation(state.get("reconciliation")),
        "topology": sanitise_topology(state.get("topology"), agents),
    }


def sanitise_metrics(metrics: Any) -> dict[str, Any]:
    if not isinstance(metrics, dict):
        return {"error": "metrics unavailable"}
    load = metrics.get("load") or {}
    return {
        "timestamp": _time(metrics.get("timestamp")),
        "cpu": {"percent": _number((metrics.get("cpu") or {}).get("percent"))},
        "memory": {"percent": _number((metrics.get("memory") or {}).get("percent"))},
        "disk": {"percent": _number((metrics.get("disk") or {}).get("percent"))},
        "load": {key: _number(load.get(key)) for key in ("one", "five", "fifteen")},
    }


def _variants(text: str) -> list[str]:
    unquoted = PERCENT_RUN.sub(lambda match: bytes.fromhex(match.group(0).replace("%", "")).decode("utf-8", "replace"), text)
    variants = [text, html.unescape(text), unquoted]
    for run in BASE64_RUN.findall(text):
        for decoder in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                variants.append(decoder(run + "=" * (-len(run) % 4)).decode("utf-8"))
            except (binascii.Error, ValueError, UnicodeDecodeError):
                continue
    return variants


def scan(data_files: dict[str, bytes], forbidden_words: set[str]) -> None:
    """Refuse a data file that carries a private-looking value, raw or decoded."""
    if set(data_files) != set(DATA_FILES):
        raise ShowcaseError("exactly the sanitised data files are scanned")
    words = {word.lower() for word in forbidden_words if len(word) >= 3}
    for name, data in data_files.items():
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ShowcaseError(f"{name} is not UTF-8") from exc
        for variant in _variants(text):
            for pattern in DENIED_PATTERNS:
                if pattern.search(variant):
                    raise ShowcaseError(f"{name} contains a denied value ({pattern.pattern[:24]}...)")
            lowered = variant.lower()
            if any(word in lowered for word in words):
                raise ShowcaseError(f"{name} contains a private name")


def checksums(files: dict[str, bytes]) -> bytes:
    return "".join(f"{hashlib.sha256(files[name]).hexdigest()}  {name}\n" for name in sorted(files)).encode()


def verify_directory(directory: Path) -> None:
    names = set()
    for line in (directory / "checksums.sha256").read_text().splitlines():
        digest, _, name = line.partition("  ")
        if name not in ARTIFACT_FILES or hashlib.sha256((directory / name).read_bytes()).hexdigest() != digest:
            raise ShowcaseError("artifact checksum mismatch")
        names.add(name)
    present = {path.name for path in directory.iterdir()}
    if names != set(ARTIFACT_FILES) or present != names | {"checksums.sha256"}:
        raise ShowcaseError("artifact directory holds unexpected files")


def publish(files: dict[str, bytes], output_root: Path) -> Path:
    """Write an immutable directory, verify it, then switch `current` to it atomically."""
    output_root.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(checksums(files)).hexdigest()[:16]
    target = output_root / digest
    if not target.is_dir():
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=output_root))
        try:
            for name, data in files.items():
                (staging / name).write_bytes(data)
                (staging / name).chmod(0o644)
            (staging / "checksums.sha256").write_bytes(checksums(files))
            (staging / "checksums.sha256").chmod(0o644)
            staging.chmod(0o755)
            os.replace(staging, target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    verify_directory(target)
    link = output_root / f".current-{os.getpid()}"
    link.unlink(missing_ok=True)
    link.symlink_to(digest)
    os.replace(link, output_root / "current")
    prune(output_root, keep=digest)
    return target


def prune(output_root: Path, keep: str) -> None:
    artifacts = sorted(
        (path for path in output_root.iterdir() if path.is_dir() and not path.is_symlink() and re.fullmatch(r"[0-9a-f]{16}", path.name)),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for stale in [path for path in artifacts if path.name != keep][KEEP_ARTIFACTS - 1:]:
        shutil.rmtree(stale, ignore_errors=True)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def forbidden_words(state: dict[str, Any], metrics: Any) -> set[str]:
    """Names that must never reach the public data: the machine's own name."""
    words = {str(node.get("label", "")) for node in (state.get("topology") or {}).get("nodes", []) if isinstance(node, dict) and node.get("kind") == "host"}
    if isinstance(metrics, dict):
        words.add(str(metrics.get("hostname", "")))
    return {word for word in words if word}


def build(root: Path, state: dict[str, Any], now: float) -> dict[str, bytes]:
    public_dir = root / "control-plane" / "dashboard" / "public"
    missing = [name for name in UI_FILES if not (public_dir / name).is_file()]
    if missing:
        raise ShowcaseError("generate the dashboard first; missing " + ", ".join(missing))
    exposure = _read_json(root / "config" / "exposure.json") or {}
    metrics = _read_json(public_dir / "metrics.json")
    alerts = _read_json(root / "runtime" / "alerts" / "state.json")
    agents = agent_presence(state.get("topology"), Path(os.environ.get("ARGUS_DOMAIN_SOCKET_ROOT", "/run/argus/domains")))
    data = {
        "dashboard-state.json": json.dumps(sanitise_state(state, alerts, public_hostnames(exposure), now, agents), indent=1, sort_keys=True).encode() + b"\n",
        "metrics.json": json.dumps(sanitise_metrics(metrics), sort_keys=True).encode() + b"\n",
    }
    scan(data, forbidden_words(state, metrics))
    return {**{name: (public_dir / name).read_bytes() for name in UI_FILES}, **data}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish the D035 public, view-only dashboard.")
    parser.add_argument("--output-root", type=Path, help="artifact root (default: runtime/argus/public-view)")
    parser.add_argument("--preview", type=Path, help="write the files to this empty directory instead of publishing")
    args = parser.parse_args(argv)
    root = repo_root()
    try:
        from argus_common import dashboard_state  # noqa: PLC0415 (reads ARGUS_ROOT at call time)

        files = build(root, dashboard_state(), datetime.now(timezone.utc).timestamp())
        if args.preview:
            if args.preview.exists() and any(args.preview.iterdir()):
                raise ShowcaseError("preview directory must be empty")
            args.preview.mkdir(parents=True, exist_ok=True)
            for name, data in files.items():
                (args.preview / name).write_bytes(data)
            print("argus-public-showcase: preview written")
            return 0
        target = publish(files, args.output_root or root / "runtime" / "argus" / "public-view")
    except (ShowcaseError, OSError, SystemExit) as exc:
        print(f"argus-public-showcase: refused, current artifact kept: {exc}", file=sys.stderr)
        return 2
    print(f"argus-public-showcase: published {target.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
