"""D035: the public status document. Built from named fields only; nothing from the state is copied through."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

HEALTH_STALE_SECONDS = 15 * 60  # same window as the dashboard's freshness badge
LABEL = re.compile(r"[A-Za-z0-9 .()-]{1,40}")
WORKLOAD_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")


class PublicStatusConfigError(ValueError):
    pass


def public_workloads(config: dict[str, Any]) -> list[tuple[str, str]]:
    """The reviewed (id, label) list. A bad entry refuses the whole list rather than guessing."""
    entries = config.get("workloads")
    if config.get("version") != 1 or not isinstance(entries, list):
        raise PublicStatusConfigError("public status config must be version 1 with a workloads list")
    listed: list[tuple[str, str]] = []
    for entry in entries:
        workload_id = entry.get("id") if isinstance(entry, dict) else None
        label = entry.get("label") if isinstance(entry, dict) else None
        if not (isinstance(workload_id, str) and WORKLOAD_ID.fullmatch(workload_id)):
            raise PublicStatusConfigError("public status workload id is invalid")
        if not (isinstance(label, str) and LABEL.fullmatch(label)):
            raise PublicStatusConfigError(f"public status label for {workload_id} is invalid")
        if workload_id in {item[0] for item in listed}:
            raise PublicStatusConfigError(f"public status lists {workload_id} twice")
        listed.append((workload_id, label))
    return listed


def utc_time(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def health_word(health: Any, now: datetime) -> tuple[str, str | None]:
    health = health if isinstance(health, dict) else {}
    checked = utc_time(health.get("lastObservedAt"))
    ok = health.get("ok")
    if checked is None or ok not in (True, False):
        return "unknown", checked
    age = (now - datetime.fromisoformat(checked.replace("Z", "+00:00"))).total_seconds()
    if age > HEALTH_STALE_SECONDS:
        return "stale", checked
    return ("healthy" if ok else "failing"), checked


def in_sync(runtime: Any) -> bool | None:
    runtime = runtime if isinstance(runtime, dict) else {}
    pinned, observed = runtime.get("pinnedImage"), runtime.get("observedImage")
    if not (isinstance(pinned, str) and pinned and isinstance(observed, str) and observed):
        return None
    return pinned == observed


def number(value: Any, digits: int = 1) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(float(value), digits)


def host_summary(metrics: Any) -> dict[str, Any]:
    metrics = metrics if isinstance(metrics, dict) else {}

    def part(name: str) -> dict[str, Any]:
        value = metrics.get(name)
        return value if isinstance(value, dict) else {}

    uptime = metrics.get("uptimeSeconds")
    return {
        "observedAt": utc_time(metrics.get("timestamp")),
        "uptimeSeconds": int(uptime) if isinstance(uptime, (int, float)) and not isinstance(uptime, bool) and uptime >= 0 else None,
        "load": {key: number(part("load").get(key), 2) for key in ("one", "five", "fifteen")},
        "cpuPercent": number(part("cpu").get("percent")),
        "memoryPercent": number(part("memory").get("percent")),
        "diskPercent": number(part("disk").get("percent")),
    }


def public_status(
    workloads: list[dict[str, Any]],
    alerts: Any,
    metrics: Any,
    config: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    by_id = {str(item.get("id")): item for item in workloads if isinstance(item, dict)}
    listed = public_workloads(config)
    shown = []
    for workload_id, label in listed:
        workload = by_id.get(workload_id)
        if workload is None:
            continue
        health, checked = health_word(workload.get("health"), now)
        shown.append({"label": label, "health": health, "checkedAt": checked, "inSync": in_sync(workload.get("runtime"))})
    alerts = alerts if isinstance(alerts, dict) else {}
    open_alerts = alerts.get("alerts")
    return {
        "generatedAt": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "workloads": shown,
        "unlistedWorkloads": len(set(by_id) - {workload_id for workload_id, _ in listed}),
        "openAlerts": len(open_alerts) if alerts.get("available") is True and isinstance(open_alerts, list) else None,
        "host": host_summary(metrics),
    }
