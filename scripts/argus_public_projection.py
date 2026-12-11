"""D035: build the public Argus showcase as a static, checksum-verified artifact.

The projection copies named fields only. Its inputs are the reviewed showcase config
(`config/argus/public-showcase.json`), the D027/D032 public allowlist and the alert
evaluator's state. A disclosure scanner checks every output file, raw and decoded,
and a failed scan publishes nothing and keeps the current artifact.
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
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class ShowcaseError(ValueError):
    """The showcase input or output is unsafe; nothing is published."""


ROOT_KEYS = {"schemaVersion", "title", "tagline", "summary", "highlights", "services"}
SERVICE_KEYS = {"workloadId", "name", "summary", "link"}
ARTIFACT_FILES = ("index.html", "showcase.json", "style.css")
STATUSES = ("operational", "degraded", "down", "unknown")
OVERALL_LABELS = {
    "operational": "All systems operational",
    "degraded": "Some services degraded",
    "down": "Partial outage",
    "unknown": "Status unavailable",
}
STALE_SECONDS = 30 * 60
ROUND_SECONDS = 15 * 60
KEEP_ARTIFACTS = 5
MAX_TEXT = 280

DENIED_PATTERNS = (
    re.compile(r"\b(?:localhost|docker\.sock|tailscale|tailnet|cloudflare|cfargotunnel|oreochiserver|caddy)\b", re.I),
    re.compile(r"\b(?:https?|wss?)://", re.I),
    re.compile(r"(?:^|[^\w<])/(?:[\w.-]+/)+"),
    re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    re.compile(r"\b(?:[0-9a-f]{1,4}:){2,7}[0-9a-f]{0,4}\b", re.I),
    re.compile(r"[\w.-]\.(?:ts\.net|internal|local|lan|home\.arpa)\b", re.I),
    re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}:\d{2,5}\b", re.I),
    re.compile(r"\b(?:sessions?|operations?|topology|audit|backups?|tokens?|passwords?|secrets?|credentials?|cookies?)\b", re.I),
    re.compile(r"\b(?:sk|ghp|gho|glpat|xox[abp])[-_][A-Za-z0-9_-]{8,}", re.I),
    re.compile(r"\b(?:fetch|XMLHttpRequest|EventSource|WebSocket)\s*\(", re.I),
    re.compile(r"sourceMappingURL", re.I),
)
BASE64_RUN = re.compile(r"[A-Za-z0-9+/_-]{24,}={0,2}")
PERCENT_RUN = re.compile(r"(?:%[0-9A-Fa-f]{2})+")
SERVICE_LINK = re.compile(r"^https://([a-z0-9.-]+)/$")


def repo_root() -> Path:
    override = os.environ.get("ARGUS_ROOT")
    return Path(override).expanduser().resolve() if override else Path(__file__).resolve().parents[1]


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ShowcaseError(f"cannot read {path.name}") from exc


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_TEXT or value != value.strip():
        raise ShowcaseError(f"{field} must be trimmed text of 1 to {MAX_TEXT} characters")
    return value


def public_hostnames(exposure: dict[str, Any]) -> dict[str, set[str]]:
    """Workload id -> its public hostnames, from the D027/D032 allowlist only."""
    rows = exposure.get("providers", {}).get("cloudflare", {}).get("publicAllowlist", [])
    return {str(row["workloadId"]): {str(name) for name in row.get("hostnames", [])} for row in rows if isinstance(row, dict)}


def validate_config(config: Any, allowlist: dict[str, set[str]]) -> dict[str, Any]:
    if not isinstance(config, dict) or set(config) != ROOT_KEYS or config["schemaVersion"] != 1:
        raise ShowcaseError("showcase config must have exactly the documented keys and schemaVersion 1")
    highlights = config["highlights"]
    services = config["services"]
    if not isinstance(highlights, list) or not 1 <= len(highlights) <= 8:
        raise ShowcaseError("highlights must list one to eight items")
    if not isinstance(services, list) or len(services) > 12:
        raise ShowcaseError("services must list at most twelve items")
    clean_services = []
    seen: set[str] = set()
    for service in services:
        if not isinstance(service, dict) or set(service) != SERVICE_KEYS:
            raise ShowcaseError("each service must have exactly workloadId, name, summary and link")
        workload = service["workloadId"]
        if workload not in allowlist or workload in seen:
            raise ShowcaseError("a showcased service must be a D027/D032 public workload, listed once")
        seen.add(workload)
        link = service["link"]
        match = SERVICE_LINK.match(link) if isinstance(link, str) else None
        if match is None or match.group(1) not in allowlist[workload]:
            raise ShowcaseError("a service link must be https://<that workload's public hostname>/")
        clean_services.append({
            "workloadId": workload,
            "name": _text(service["name"], "service name"),
            "summary": _text(service["summary"], "service summary"),
            "link": link,
        })
    return {
        "title": _text(config["title"], "title"),
        "tagline": _text(config["tagline"], "tagline"),
        "summary": _text(config["summary"], "summary"),
        "highlights": [_text(item, "highlight") for item in highlights],
        "services": clean_services,
    }


def _parse_time(value: Any) -> float | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp()


def service_statuses(workloads: list[str], alerts: Any, now: float) -> tuple[dict[str, str], float | None]:
    """Coarse status per workload from `health:<id>` alerts; unknown when the evaluator is silent or stale."""
    generated = _parse_time(alerts.get("generatedAt")) if isinstance(alerts, dict) else None
    rows = alerts.get("alerts") if isinstance(alerts, dict) else None
    if generated is None or not isinstance(rows, list) or now - generated > STALE_SECONDS or generated > now + 300:
        return {workload: "unknown" for workload in workloads}, None
    severity = {
        str(row.get("id", ""))[len("health:"):]: str(row.get("severity", ""))
        for row in rows
        if isinstance(row, dict) and str(row.get("id", "")).startswith("health:")
    }
    statuses = {}
    for workload in workloads:
        level = severity.get(workload)
        statuses[workload] = "operational" if level is None else "down" if level == "page" else "degraded"
    return statuses, generated


def overall_status(statuses: list[str]) -> str:
    if not statuses:
        return "operational"
    for level in ("down", "unknown", "degraded"):
        if level in statuses:
            return level
    return "operational"


def rounded_utc(timestamp: float) -> str:
    stamp = int(timestamp) - int(timestamp) % ROUND_SECONDS
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def project(config: dict[str, Any], alerts: Any, now: float) -> dict[str, Any]:
    """The public document: named fields only. Workload ids never leave this function."""
    workloads = [service["workloadId"] for service in config["services"]]
    statuses, generated = service_statuses(workloads, alerts, now)
    services = [
        {"name": service["name"], "summary": service["summary"], "link": service["link"], "status": statuses[service["workloadId"]]}
        for service in config["services"]
    ]
    overall = overall_status([item["status"] for item in services])
    return {
        "schemaVersion": 1,
        "title": config["title"],
        "tagline": config["tagline"],
        "summary": config["summary"],
        "highlights": list(config["highlights"]),
        "overall": overall,
        "services": services,
        "updated": rounded_utc(generated if generated is not None else now),
    }


STYLE = """\
:root{color-scheme:dark;--bg:#0b0d12;--panel:#12151d;--line:#232836;--text:#e8ebf2;--muted:#9aa3b5;
--ok:#3ecf8e;--warn:#f5b84a;--bad:#f06a6a;--unk:#7d8597;--accent:#8ab4ff}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1200px 600px at 20% -10%,#1a2033 0,var(--bg) 60%);color:var(--text);
font:16px/1.6 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;min-height:100vh}
main{max-width:820px;margin:0 auto;padding:4.5rem 1.5rem 3rem}
.eyebrow{letter-spacing:.18em;text-transform:uppercase;font-size:.75rem;color:var(--accent);margin:0 0 .75rem}
h1{font-size:clamp(2.4rem,6vw,3.4rem);line-height:1.05;margin:0 0 .75rem;letter-spacing:-.02em}
.tagline{font-size:1.25rem;color:var(--text);margin:0 0 1rem}
.summary{color:var(--muted);margin:0 0 2.5rem;max-width:62ch}
.banner{display:flex;align-items:center;gap:.75rem;padding:1rem 1.25rem;border:1px solid var(--line);
border-radius:14px;background:var(--panel);margin-bottom:2.5rem;font-weight:600}
.dot{width:.7rem;height:.7rem;border-radius:50%;flex:none;background:var(--unk)}
.operational .dot{background:var(--ok);box-shadow:0 0 0 4px rgba(62,207,142,.15)}
.degraded .dot{background:var(--warn);box-shadow:0 0 0 4px rgba(245,184,74,.15)}
.down .dot{background:var(--bad);box-shadow:0 0 0 4px rgba(240,106,106,.15)}
h2{font-size:.8rem;letter-spacing:.14em;text-transform:uppercase;color:var(--muted);margin:2.5rem 0 1rem}
ul.highlights{list-style:none;padding:0;margin:0;display:grid;gap:.75rem;grid-template-columns:repeat(auto-fit,minmax(300px,1fr))}
ul.highlights li{padding:1rem 1.1rem;border:1px solid var(--line);border-radius:12px;background:var(--panel)}
.services{display:grid;gap:.75rem}
.service{display:flex;justify-content:space-between;align-items:center;gap:1rem;padding:1rem 1.25rem;
border:1px solid var(--line);border-radius:12px;background:var(--panel)}
.service a{color:var(--text);font-weight:600;text-decoration:none}
.service a:hover{color:var(--accent)}
.service p{margin:.15rem 0 0;color:var(--muted);font-size:.92rem}
.pill{display:inline-flex;align-items:center;gap:.45rem;font-size:.85rem;color:var(--muted);white-space:nowrap}
footer{margin-top:3rem;padding-top:1.25rem;border-top:1px solid var(--line);color:var(--muted);font-size:.85rem}
"""


def render_html(document: dict[str, Any]) -> str:
    esc = html.escape
    highlights = "".join(f"<li>{esc(item)}</li>" for item in document["highlights"])
    services = "".join(
        f'<div class="service {esc(item["status"])}"><div><a href="{esc(item["link"])}" rel="noopener">{esc(item["name"])}</a>'
        f'<p>{esc(item["summary"])}</p></div><span class="pill"><span class="dot"></span>{esc(item["status"].capitalize())}</span></div>'
        for item in document["services"]
    )
    services_block = f'<h2>Services</h2><div class="services">{services}</div>' if services else ""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{esc(document["title"])}</title><meta name="description" content="{esc(document["tagline"])}">'
        '<meta name="referrer" content="no-referrer"><link rel="stylesheet" href="style.css"></head><body><main>'
        f'<p class="eyebrow">Infrastructure</p><h1>{esc(document["title"])}</h1>'
        f'<p class="tagline">{esc(document["tagline"])}</p><p class="summary">{esc(document["summary"])}</p>'
        f'<div class="banner {esc(document["overall"])}"><span class="dot"></span>{esc(OVERALL_LABELS[document["overall"]])}</div>'
        f'<h2>What it does</h2><ul class="highlights">{highlights}</ul>{services_block}'
        f'<footer>Updated {esc(document["updated"])}. This page is generated; it offers no controls.</footer>'
        "</main></body></html>\n"
    )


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


def scan(files: dict[str, bytes], allowed_links: set[str], forbidden_words: set[str]) -> None:
    """Refuse any output that carries a private-looking value, raw or decoded."""
    if set(files) != set(ARTIFACT_FILES):
        raise ShowcaseError("artifact must contain exactly the showcase files")
    for name, data in files.items():
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ShowcaseError(f"{name} is not UTF-8") from exc
        for link in sorted(allowed_links, key=len, reverse=True):
            text = text.replace(link, " ")
        lowered_words = {word.lower() for word in forbidden_words if word}
        for variant in _variants(text):
            for pattern in DENIED_PATTERNS:
                if pattern.search(variant):
                    raise ShowcaseError(f"{name} contains a denied value ({pattern.pattern[:24]}...)")
            lowered = variant.lower()
            for word in lowered_words:
                if re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", lowered):
                    raise ShowcaseError(f"{name} contains an internal identifier")


def forbidden_identifiers(root: Path) -> set[str]:
    """Workload ids and trust-domain names, which must never reach the page."""
    words: set[str] = set()
    workloads = _load(root / "config" / "workloads.json").get("workloads", [])
    words.update(str(item.get("id", "")) for item in workloads if isinstance(item, dict))
    domains = _load(root / "config" / "argus" / "domains.json").get("domains", [])
    words.update(str(item.get("id", "")) for item in domains if isinstance(item, dict))
    return {word for word in words if word}


def build_files(document: dict[str, Any]) -> dict[str, bytes]:
    return {
        "index.html": render_html(document).encode("utf-8"),
        "showcase.json": (json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"),
        "style.css": STYLE.encode("utf-8"),
    }


def checksums(files: dict[str, bytes]) -> bytes:
    return "".join(f"{hashlib.sha256(files[name]).hexdigest()}  {name}\n" for name in sorted(files)).encode()


def verify_directory(directory: Path) -> None:
    listed = (directory / "checksums.sha256").read_text().splitlines()
    names = set()
    for line in listed:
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
            (staging / "checksums.sha256").write_bytes(checksums(files))
            for path in staging.iterdir():
                path.chmod(0o644)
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


def build(root: Path, now: float) -> tuple[dict[str, Any], dict[str, bytes]]:
    allowlist = public_hostnames(_load(root / "config" / "exposure.json"))
    config = validate_config(_load(root / "config" / "argus" / "public-showcase.json"), allowlist)
    try:
        alerts = json.loads((root / "runtime" / "alerts" / "state.json").read_text())
    except (OSError, UnicodeError, json.JSONDecodeError):
        alerts = None
    document = project(config, alerts, now)
    files = build_files(document)
    scan(files, {service["link"] for service in config["services"]}, forbidden_identifiers(root))
    return document, files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the D035 public showcase artifact.")
    parser.add_argument("--output-root", type=Path, help="artifact root (default: runtime/argus/public-view)")
    parser.add_argument("--preview", type=Path, help="write the files to this empty directory instead of publishing")
    args = parser.parse_args(argv)
    root = repo_root()
    try:
        document, files = build(root, datetime.now(timezone.utc).timestamp())
        if args.preview:
            if args.preview.exists() and any(args.preview.iterdir()):
                raise ShowcaseError("preview directory must be empty")
            args.preview.mkdir(parents=True, exist_ok=True)
            for name, data in files.items():
                (args.preview / name).write_bytes(data)
            print(f"argus-public-showcase: preview written, overall={document['overall']}")
            return 0
        target = publish(files, args.output_root or root / "runtime" / "argus" / "public-view")
    except (ShowcaseError, OSError) as exc:
        print(f"argus-public-showcase: refused, current artifact kept: {exc}", file=sys.stderr)
        return 2
    print(f"argus-public-showcase: published {target.name}, overall={document['overall']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
