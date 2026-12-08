#!/usr/bin/env python3
"""Firewall-only sandbox discovery, planning, verification, and recovery."""

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any

import argus_domains

from argus_firewall import (
    INTERFACE,
    FirewallPolicyError,
    canonical_digest,
    render_firewall,
    validate_connectivity,
    validate_endpoints,
    validate_networks,
)


DOMAINS = set(argus_domains.ids(kind="workload"))
BUILTIN_NETWORKS = {"bridge", "host", "none"}
MAX_CONFIG_BYTES = 65536
MAX_RUNTIME_OUTPUT_BYTES = 1048576
MAX_PROJECTS = 64
# D033: typed-deploy workloads allowed an egress bridge, each by the decision that
# authorized it. Anything else declaring egress is refused.
TYPED_EGRESS_DECISIONS = {"concordance-editor": "D033"}
TYPED_EGRESS_ALLOW = (("tcp", 443),)
# The RootlessKit slirp4netns resolver every cell sees (as hastur's cutover spec).
TYPED_EGRESS_RESOLVER = "10.0.2.3"


class FirewallOperationError(RuntimeError):
    """Stable fail-closed orchestration error."""


class DuplicateJsonKey(ValueError):
    pass


def _duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateJsonKey
        result[key] = value
    return result


def load_json(path: Path) -> Any:
    content = path.read_bytes()
    if len(content) > MAX_CONFIG_BYTES:
        raise FirewallOperationError("configuration exceeds the bounded input limit")
    try:
        return json.loads(content, object_pairs_hook=_duplicates)
    except (DuplicateJsonKey, json.JSONDecodeError, RecursionError, UnicodeError, ValueError) as error:
        raise FirewallOperationError("configuration is not valid bounded JSON") from error


class Runner:
    def run(self, command: list[str], *, check: bool = True, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                command,
                check=check,
                input=input_text,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=30,
            )
        except subprocess.TimeoutExpired as error:
            raise FirewallOperationError("required runtime command timed out") from error
        except subprocess.CalledProcessError as error:
            raise FirewallOperationError("required runtime command failed") from error

    def text(self, command: list[str]) -> str:
        value = self.run(command).stdout
        if len(value.encode()) > MAX_RUNTIME_OUTPUT_BYTES:
            raise FirewallOperationError("required runtime output exceeds the bounded limit")
        return value.strip()


def _runtime_json(value: str, label: str) -> Any:
    try:
        return json.loads(value, object_pairs_hook=_duplicates)
    except (DuplicateJsonKey, json.JSONDecodeError, RecursionError, UnicodeError, ValueError) as error:
        raise FirewallOperationError(f"{label} is not valid bounded JSON") from error


def _sandbox_specs(root: Path) -> tuple[dict[str, dict[str, Any]], Any]:
    script = root / "scripts" / "argus-m5-workload-cutover"
    loader = importlib.machinery.SourceFileLoader("argus_workload_cutover_policy", str(script))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise FirewallOperationError("workload policy module cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module.SPECS, module.domain_egress


def configured_projects(root: Path, domain: str) -> dict[str, str]:
    payload = load_json(root / "config" / "workloads.json")
    workloads = payload.get("workloads") if isinstance(payload, dict) else None
    if not isinstance(workloads, list):
        raise FirewallOperationError("workload inventory is invalid")
    projects: dict[str, str] = {}
    seen_projects: set[str] = set()
    for workload in workloads:
        if not isinstance(workload, dict):
            raise FirewallOperationError("workload inventory entry is invalid")
        migration = workload.get("migration")
        runtime = workload.get("runtime")
        if (
            workload.get("lifecycle") != "active"
            or not isinstance(migration, dict)
            or migration.get("targetTrustDomain") != domain
        ):
            continue
        if not isinstance(runtime, dict):
            raise FirewallOperationError("sandbox workload runtime identity is missing")
        workload_id = workload.get("id")
        project = runtime.get("composeProject")
        if not isinstance(workload_id, str) or not workload_id or not isinstance(project, str) or not project:
            raise FirewallOperationError("sandbox workload project identity is invalid")
        if workload_id in projects or project in seen_projects:
            raise FirewallOperationError("sandbox workload project identity is duplicated")
        projects[workload_id] = project
        seen_projects.add(project)
    if len(projects) > MAX_PROJECTS:
        raise FirewallOperationError("sandbox domain exceeds the bounded project limit")
    return dict(sorted(projects.items()))


def typed_projects(root: Path, domain: str) -> dict[str, dict[str, str]]:
    """Image-pinned typed-deploy projects that may run in the domain (#354).

    They are optional at runtime, never get egress or connectivity, and must
    declare a stable bridge (manifest runtime.compose.bridge) so the rendered
    policy does not change across stop/deploy cycles.
    """
    cutover = configured_projects(root, domain)
    payload = load_json(root / "config" / "workloads.json")
    classification = load_json(root / "config" / "argus" / "workload-classification.json")
    classes = classification.get("workloads") if isinstance(classification, dict) else None
    if not isinstance(classes, dict):
        raise FirewallOperationError("workload classification is invalid")
    result: dict[str, dict[str, str]] = {}
    for workload in payload["workloads"]:
        workload_id = workload.get("id")
        if workload_id in cutover:
            continue
        state = classes.get(workload_id)
        actions = workload.get("actions")
        if (
            not isinstance(state, dict)
            or state.get("trustDomain") != domain
            or not isinstance(actions, dict)
            or actions.get("sandboxReconcileOnly") is True
        ):
            continue
        manifest = load_json(root / "workloads" / str(workload_id) / "manifest.json")
        operations = manifest.get("operations") if isinstance(manifest, dict) else None
        deploy = operations.get("deploy") if isinstance(operations, dict) else None
        if not isinstance(deploy, dict) or deploy.get("allowed") is not True:
            continue
        runtime = workload.get("runtime")
        manifest_runtime = manifest.get("runtime")
        compose = manifest_runtime.get("compose") if isinstance(manifest_runtime, dict) else None
        project = runtime.get("composeProject") if isinstance(runtime, dict) else None
        bridge = compose.get("bridge") if isinstance(compose, dict) else None
        if (
            not isinstance(project, str)
            or not project
            or not isinstance(compose, dict)
            or compose.get("project") != project
            or project in cutover.values()
        ):
            raise FirewallOperationError("typed-deploy workload project identity is invalid")
        if not isinstance(bridge, str) or not bridge.startswith("argus-") or not INTERFACE.fullmatch(bridge):
            raise FirewallOperationError("typed-deploy workload lacks a stable bridge declaration")
        if any(item["project"] == project or bridge in _typed_interfaces(item) for item in result.values()):
            raise FirewallOperationError("typed-deploy workload identity is duplicated")
        entry: dict[str, Any] = {"project": project, "bridge": bridge}
        if "egress" in compose:
            entry["egress"] = _typed_egress(str(workload_id), domain, bridge, compose["egress"])
            if any(entry["egress"]["bridge"] in _typed_interfaces(item) for item in result.values()):
                raise FirewallOperationError("typed-deploy workload identity is duplicated")
        result[str(workload_id)] = entry
    return dict(sorted(result.items()))


def _typed_interfaces(entry: dict[str, Any]) -> set[str]:
    return {entry["bridge"], *([entry["egress"]["bridge"]] if "egress" in entry else [])}


def _typed_egress(workload_id: str, domain: str, bridge: str, declaration: Any) -> dict[str, str]:
    """Validate a D033 egress declaration: decision-named, prod cell, own bridge, one service, HTTPS only."""
    if workload_id not in TYPED_EGRESS_DECISIONS:
        raise FirewallOperationError("typed-deploy egress is not authorized by a decision")
    if argus_domains.role(domain) != "prod":
        raise FirewallOperationError("typed-deploy egress is allowed only in the prod cell")
    if not isinstance(declaration, dict) or set(declaration) != {"bridge", "service", "allow", "reason"}:
        raise FirewallOperationError("typed-deploy egress declaration does not match the reviewed contract")
    egress_bridge = declaration["bridge"]
    if (
        not isinstance(egress_bridge, str)
        or not egress_bridge.startswith("argus-")
        or not INTERFACE.fullmatch(egress_bridge)
        or egress_bridge == bridge
    ):
        raise FirewallOperationError("typed-deploy egress needs its own stable bridge")
    service = declaration["service"]
    reason = declaration["reason"]
    if not isinstance(service, str) or not service or not isinstance(reason, str) or not reason.strip():
        raise FirewallOperationError("typed-deploy egress needs a service and a reason")
    allow = declaration["allow"]
    if not isinstance(allow, list) or [tuple(item) if isinstance(item, list) else item for item in allow] != list(TYPED_EGRESS_ALLOW):
        raise FirewallOperationError("typed-deploy egress allows only HTTPS")
    return {"bridge": egress_bridge, "service": service, "reason": reason}


def rootless_child_pid(domain: str, runner: Runner) -> int:
    user = f"argus-{domain}"
    try:
        pwd.getpwnam(user)
    except KeyError as error:
        raise FirewallOperationError("sandbox runtime user is missing") from error
    pids = runner.text(["pgrep", "-u", user, "-x", "dockerd"]).splitlines()
    if len(pids) != 1 or not pids[0].isdigit():
        raise FirewallOperationError("sandbox Docker daemon identity is ambiguous")
    parent = runner.text(["ps", "-o", "ppid=", "-p", pids[0]]).strip()
    if not parent.isdigit():
        raise FirewallOperationError("sandbox RootlessKit namespace is unavailable")
    command_line = Path(f"/proc/{parent}/cmdline").read_bytes().replace(b"\0", b" ")
    expected = f"--state-dir=/var/lib/argus/{domain}/rootlesskit".encode()
    if expected not in command_line:
        raise FirewallOperationError("sandbox RootlessKit namespace identity does not match")
    try:
        child_namespace = os.readlink(f"/proc/{parent}/ns/net")
        host_namespace = os.readlink("/proc/1/ns/net")
    except OSError as error:
        raise FirewallOperationError("sandbox RootlessKit network namespace is unavailable") from error
    if child_namespace == host_namespace:
        raise FirewallOperationError("sandbox RootlessKit child is in the host network namespace")
    return int(parent)


def _docker(domain: str, *arguments: str) -> list[str]:
    return ["docker", "--host", f"unix:///var/lib/argus/{domain}/docker.sock", *arguments]


DEV_DOMAIN = argus_domains.cell("sandbox")  # D030: dev runs live only in the sandbox cell
DEV_CAP_ADD = {"NET_BIND_SERVICE", "CAP_NET_BIND_SERVICE"}


def _loopback_only_dev(container: dict[str, Any], running: dict[str, dict[str, Any]], depth: int = 0) -> bool:
    """D029: a dev run container scripts/argus-dev-sandbox started, with no interface beyond loopback.

    It has the argus.dev label and no Compose identity, runs unprivileged in no host
    namespace, and its network mode is none or the netns of one dev container (running
    or exited) that is itself none. Such a container has nothing for the domain policy
    to filter. `running` maps full IDs to inspect data for the running containers plus
    any netns owners.
    """
    config = container.get("Config") or {}
    host = container.get("HostConfig") or {}
    settings = container.get("NetworkSettings") or {}
    if not isinstance(config, dict) or not isinstance(host, dict) or not isinstance(settings, dict):
        return False
    labels = config.get("Labels") or {}
    if not isinstance(labels, dict) or labels.get("argus.dev") != "1":
        return False
    if any(str(key).startswith("com.docker.compose.") for key in labels):
        return False
    if host.get("Privileged") is not False or any(host.get(key) == "host" for key in ("PidMode", "IpcMode", "UsernsMode", "UTSMode")):
        return False
    if not set(host.get("CapAdd") or []) <= DEV_CAP_ADD:
        return False
    networks = settings.get("Networks") or {}
    if not isinstance(networks, dict) or set(networks) - {"none"}:
        return False
    if any(isinstance(item, dict) and item.get("IPAddress") for item in networks.values()):
        return False
    mode = host.get("NetworkMode")
    if mode == "none":
        return True
    target = str(mode).removeprefix("container:") if isinstance(mode, str) else ""
    owner = running.get(target)
    return depth == 0 and owner is not None and (owner.get("HostConfig") or {}).get("NetworkMode") == "none" \
        and _loopback_only_dev(owner, running, depth + 1)


def discover_runtime(root: Path, domain: str, runner: Runner) -> dict[str, Any]:
    if domain not in DOMAINS:
        raise FirewallOperationError("unsupported sandbox domain")
    expected_projects = configured_projects(root, domain)
    typed = typed_projects(root, domain)
    typed_bridges = {item["project"]: item["bridge"] for item in typed.values()}
    typed_interfaces = {item["project"]: _typed_interfaces(item) for item in typed.values()}
    # Egress bridge -> (project, the one service allowed to join it).
    egress_members = {
        item["egress"]["bridge"]: (item["project"], item["egress"]["service"]) for item in typed.values() if "egress" in item
    }
    # A domain may hold only typed-deploy projects (personal-managed: nodens-production).
    # The sandbox cell holds no workloads at all: only dev runs, which never get a network.
    if not expected_projects and not typed_bridges and domain != DEV_DOMAIN:
        raise FirewallOperationError("sandbox domain has no configured projects")
    child = rootless_child_pid(domain, runner)
    network_ids = runner.text(_docker(domain, "network", "ls", "-q")).splitlines()
    if not network_ids:
        raise FirewallOperationError("sandbox Docker network inventory is empty")
    raw_networks = _runtime_json(
        runner.text(_docker(domain, "network", "inspect", *network_ids)),
        "Docker network inventory",
    )
    if not isinstance(raw_networks, list):
        raise FirewallOperationError("Docker network inventory must be a list")
    mappings: list[dict[str, str]] = []
    for network in raw_networks:
        if not isinstance(network, dict):
            raise FirewallOperationError("Docker network inventory entry must be an object")
        name = network.get("Name")
        if name in BUILTIN_NETWORKS:
            continue
        if network.get("Driver") != "bridge":
            raise FirewallOperationError("sandbox contains an unsupported custom network")
        labels = network.get("Labels") or {}
        if not isinstance(labels, dict):
            raise FirewallOperationError("custom bridge labels are invalid")
        project = labels.get("com.docker.compose.project")
        logical_network = labels.get("com.docker.compose.network")
        network_id = network.get("Id")
        if not isinstance(project, str) or not isinstance(logical_network, str):
            raise FirewallOperationError("custom bridge lacks canonical Compose identity")
        options = network.get("Options") or {}
        if not isinstance(options, dict):
            raise FirewallOperationError("custom bridge options are invalid")
        interface = options.get("com.docker.network.bridge.name") or f"br-{str(network_id)[:12]}"
        mappings.append(
            {
                "project": project,
                "network": logical_network,
                "networkId": str(network_id),
                "interface": str(interface),
            }
        )
    mappings = validate_networks(mappings)
    observed = {item["project"] for item in mappings}
    # Unknown projects still refuse. A cutover project with no Compose network
    # (never deployed or torn down) gets no rules, so it stays denied, and is
    # reported as absent; a re-created network needs a re-plan anyway.
    if not observed <= set(expected_projects.values()) | set(typed_bridges):
        raise FirewallOperationError("configured and observed sandbox projects differ")
    present_projects = {key: value for key, value in expected_projects.items() if value in observed}
    absent_projects = {key: value for key, value in expected_projects.items() if key not in present_projects}
    configured = set(present_projects.values())
    if any(
        item["project"] in typed_interfaces and item["interface"] not in typed_interfaces[item["project"]]
        for item in mappings
    ):
        raise FirewallOperationError("typed-deploy bridge does not match its declaration")
    raw_links = _runtime_json(
        runner.text(["nsenter", "-t", str(child), "-n", "ip", "-json", "link", "show"]),
        "sandbox interface inventory",
    )
    if not isinstance(raw_links, list):
        raise FirewallOperationError("sandbox interface inventory must be a list")
    link_names = {item.get("ifname") for item in raw_links if isinstance(item, dict)}
    mapped_interfaces = {item["interface"] for item in mappings}
    if not mapped_interfaces <= link_names:
        raise FirewallOperationError("a resolved sandbox bridge is absent from the live namespace")
    managed_links = {
        name
        for name in link_names
        if isinstance(name, str) and (name.startswith("br-") or name.startswith("argus-"))
    }
    if managed_links != mapped_interfaces:
        raise FirewallOperationError("live sandbox contains an unknown managed bridge")

    container_ids = runner.text(_docker(domain, "ps", "-q")).splitlines()
    if not container_ids and configured:
        raise FirewallOperationError("sandbox running container inventory is empty")
    raw_containers = _runtime_json(
        runner.text(_docker(domain, "inspect", *container_ids)),
        "Docker container inventory",
    ) if container_ids else []
    if not isinstance(raw_containers, list):
        raise FirewallOperationError("Docker container inventory must be a list")
    endpoint_map: dict[tuple[str, str, str], set[str]] = {}
    containers: list[dict[str, Any]] = []
    running_by_id = {str(item.get("Id")): item for item in raw_containers if isinstance(item, dict)}
    if domain == DEV_DOMAIN:
        # A dev run's netns owner may have exited while a joined container still runs; inspect it too.
        missing = sorted({
            str(((item.get("HostConfig") or {}).get("NetworkMode") or "")).removeprefix("container:")
            for item in running_by_id.values()
            if str(((item.get("HostConfig") or {}).get("NetworkMode") or "")).startswith("container:")
        } - set(running_by_id))
        missing = [item for item in missing if re.fullmatch(r"[0-9a-f]{64}", item)]
        if missing:
            owners = _runtime_json(runner.text(_docker(domain, "inspect", *missing)), "Docker owner inventory")
            if not isinstance(owners, list):
                raise FirewallOperationError("Docker owner inventory must be a list")
            for owner in owners:
                if isinstance(owner, dict):
                    running_by_id.setdefault(str(owner.get("Id")), owner)
    for container in raw_containers:
        if not isinstance(container, dict):
            raise FirewallOperationError("Docker container inventory entry must be an object")
        if domain == DEV_DOMAIN and _loopback_only_dev(container, running_by_id):
            continue
        config = container.get("Config") or {}
        state = container.get("State") or {}
        network_settings_root = container.get("NetworkSettings") or {}
        if not isinstance(config, dict) or not isinstance(state, dict) or not isinstance(network_settings_root, dict):
            raise FirewallOperationError("running container metadata is invalid")
        labels = config.get("Labels") or {}
        if not isinstance(labels, dict):
            raise FirewallOperationError("running container labels are invalid")
        project = labels.get("com.docker.compose.project")
        service = labels.get("com.docker.compose.service")
        if project not in observed or not isinstance(service, str) or not service:
            raise FirewallOperationError("running container lacks configured Compose identity")
        pid = state.get("Pid")
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise FirewallOperationError("running container PID is invalid")
        network_settings = network_settings_root.get("Networks") or {}
        if not isinstance(network_settings, dict) or not network_settings:
            raise FirewallOperationError("running container network identity is missing")
        container_networks: list[str] = []
        for _network_name, attachment in network_settings.items():
            attachment_network_id = attachment.get("NetworkID") if isinstance(attachment, dict) else None
            matching = [
                item
                for item in mappings
                if item["project"] == project and item["networkId"] == attachment_network_id
            ]
            if len(matching) != 1:
                raise FirewallOperationError("container network does not resolve canonically")
            logical_network = matching[0]["network"]
            if matching[0]["interface"] in egress_members and egress_members[matching[0]["interface"]] != (project, service):
                raise FirewallOperationError("only the declared service may join a typed-deploy egress bridge")
            address = attachment.get("IPAddress") if isinstance(attachment, dict) else None
            if not isinstance(address, str) or not address:
                raise FirewallOperationError("container endpoint address is missing")
            endpoint_map.setdefault((project, logical_network, service), set()).add(address)
            container_networks.append(logical_network)
        containers.append(
            {
                "project": project,
                "service": service,
                "pid": pid,
                "networks": sorted(container_networks),
            }
        )
    endpoints = validate_endpoints(
        [
            {"project": key[0], "network": key[1], "service": key[2], "addresses": sorted(addresses)}
            for key, addresses in endpoint_map.items()
        ]
    )
    # Typed projects were validated above; downstream policy sees only cutover
    # projects plus their declared bridges, so it is identical whether they run.
    return {
        "childPid": child,
        "configuredProjects": present_projects,
        "absentProjects": absent_projects,
        "typedBridges": dict(sorted(typed_bridges.items())),
        "typedEgress": {
            workload: {
                "interface": item["egress"]["bridge"],
                "resolver": TYPED_EGRESS_RESOLVER,
                "allow": TYPED_EGRESS_ALLOW,
                "reason": item["egress"]["reason"],
            }
            for workload, item in typed.items()
            if "egress" in item
        },
        "networks": [item for item in mappings if item["project"] in configured],
        "endpoints": [item for item in endpoints if item["project"] in configured],
        "containers": sorted(
            (item for item in containers if item["project"] in configured),
            key=lambda item: (item["project"], item["service"]),
        ),
    }


def declared_egress(root: Path, domain: str) -> dict[str, dict[str, Any]]:
    specs, domain_egress = _sandbox_specs(root)
    result: dict[str, dict[str, Any]] = {}
    for workload, policy in domain_egress(domain).items():
        result[workload] = {
            "project": str(specs[workload]["project"]),
            "resolver": str(policy["resolver"]),
            "allow": tuple((str(protocol), int(port)) for protocol, port in policy["allow"]),
            "reason": str(policy["reason"]),
        }
    return result


def active_connectivity(root: Path, projects: set[str], now: datetime) -> list[dict[str, Any]]:
    policies = validate_connectivity(load_json(root / "config" / "sandbox-connectivity.json"), now=now)
    active: list[dict[str, Any]] = []
    for policy in policies:
        source_in_domain = policy["sourceProject"] in projects
        target_in_domain = policy["targetProject"] in projects
        if source_in_domain != target_in_domain:
            raise FirewallOperationError("cross-domain connectivity policy is forbidden")
        if source_in_domain:
            active.append(policy)
    return active


def _sha256_text(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode()).hexdigest()


def build_plan(root: Path, domain: str, runner: Runner, *, now: datetime | None = None) -> dict[str, Any]:
    observed = discover_runtime(root, domain, runner)
    projects = set(observed["configuredProjects"].values())
    absent = observed["absentProjects"]
    # Cross-domain checks see the whole domain; rules only name present projects.
    connectivity = [
        policy
        for policy in active_connectivity(root, projects | set(absent.values()), now or datetime.now(timezone.utc))
        if policy["sourceProject"] in projects and policy["targetProject"] in projects
    ]
    egress = {
        workload: policy for workload, policy in declared_egress(root, domain).items() if workload not in absent
    }
    rendered = render_firewall(
        domain,
        observed["networks"],
        typed_bridges=observed["typedBridges"],
        egress=egress,
        typed_egress=observed["typedEgress"],
        connectivity=connectivity,
        endpoints=observed["endpoints"],
    )
    # Typed egress joins the digests under the same key; empty, digests are unchanged.
    egress = {**egress, **observed["typedEgress"]}
    canonical = {
        "schemaVersion": 1,
        "domain": domain,
        "configuredProjects": observed["configuredProjects"],
        "absentProjects": observed["absentProjects"],
        "networks": observed["networks"],
        "endpoints": observed["endpoints"],
        "connectivity": connectivity,
        "egress": egress,
        "renderedDigest": _sha256_text(rendered),
    }
    return {
        **canonical,
        "mappingDigest": canonical_digest(
            {"networks": observed["networks"], "endpoints": observed["endpoints"]}
        ),
        "policyDigest": canonical_digest({"connectivity": connectivity, "egress": egress}),
        "planDigest": canonical_digest(canonical),
        "rendered": rendered,
        "childPid": observed["childPid"],
        "containers": observed["containers"],
    }


def probe_connectivity(root: Path, plan: dict[str, Any], runner: Runner) -> dict[str, Any]:
    """Probe every directed project pair concurrently from existing namespaces."""
    specs, _domain_egress = _sandbox_specs(root)
    domain = str(plan["domain"])
    # Only specs of present configured workloads: SPECS still holds retired
    # workloads (legacy nodens) and absent ones, which have nothing to probe.
    project_specs = {
        str(spec["project"]): spec
        for workload, spec in specs.items()
        if str(spec["domain"]) == domain and workload in plan["configuredProjects"]
    }
    configured_projects = set(plan["configuredProjects"].values())
    if set(project_specs) != configured_projects:
        raise FirewallOperationError("probe project identities differ from configured inventory")
    containers = plan["containers"]
    endpoints = plan["endpoints"]
    source_pids: dict[str, int] = {}
    source_networks: dict[str, set[str]] = {}
    targets: dict[str, tuple[str, int, str, str]] = {}
    for project in sorted(configured_projects):
        source_matches = [
            item for item in containers if item["project"] == project and item["service"] == "argus-ingress"
        ]
        if len(source_matches) != 1:
            raise FirewallOperationError("project probe source is missing or ambiguous")
        spec = project_specs[project]
        target_service = str(spec["endpoint_service"])
        endpoint_matches = [
            item for item in endpoints if item["project"] == project and item["service"] == target_service
        ]
        if len(endpoint_matches) != 1 or len(endpoint_matches[0]["addresses"]) != 1:
            raise FirewallOperationError("project probe target is missing or ambiguous")
        endpoint = endpoint_matches[0]
        addresses = endpoint["addresses"]
        source_pids[project] = int(source_matches[0]["pid"])
        source_networks[project] = set(source_matches[0]["networks"])
        targets[project] = (
            addresses[0],
            int(spec["endpoint_port"]),
            str(endpoint["network"]),
            target_service,
        )

    def probe(source: str, target: str) -> dict[str, Any]:
        address, port, target_network, target_service = targets[target]
        program = (
            "import socket,sys; "
            f"s=socket.socket(); s.settimeout(1.5); "
            f"rc=s.connect_ex(({address!r},{port})); s.close(); sys.exit(0 if rc == 0 else 1)"
        )
        result = runner.run(
            ["nsenter", "-t", str(source_pids[source]), "-n", "python3", "-c", program],
            check=False,
        )
        reachable = result.returncode == 0
        expected = source == target or any(
            policy["sourceProject"] == source
            and policy["sourceNetwork"] in source_networks[source]
            and policy["targetProject"] == target
            and policy["targetNetwork"] == target_network
            and policy["targetService"] == target_service
            and policy["protocol"] == "tcp"
            and policy["destinationPort"] == port
            for policy in plan["connectivity"]
        )
        return {
            "sourceProject": source,
            "targetProject": target,
            "expectedReachable": expected,
            "reachable": reachable,
            "passed": reachable == expected,
        }

    pairs = [(source, target) for source in sorted(configured_projects) for target in sorted(configured_projects)]
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, min(16, len(pairs)))) as executor:
        futures = {executor.submit(probe, source, target): (source, target) for source, target in pairs}
        for future in as_completed(futures):
            results.append(future.result())
    results.sort(key=lambda item: (item["sourceProject"], item["targetProject"]))
    failures = [item for item in results if not item["passed"]]
    return {
        "schemaVersion": 1,
        "domain": domain,
        "result": "pass" if not failures else "fail",
        "ownProjectChecks": len(configured_projects),
        "crossProjectChecks": len(pairs) - len(configured_projects),
        "passedChecks": len(results) - len(failures),
        "totalChecks": len(results),
        "unexpectedReachability": sum(
            1 for item in failures if item["reachable"] and not item["expectedReachable"]
        ),
        "unexpectedDenial": sum(
            1 for item in failures if not item["reachable"] and item["expectedReachable"]
        ),
        "checks": results,
    }


def _table_names(domain: str) -> tuple[str, str]:
    suffix = domain.replace("-", "_")
    return f"argus_{suffix}", f"argus_{suffix}_nat"


def normalized_rules(runner: Runner, child: int, domain: str) -> str:
    main, nat = _table_names(domain)
    main_rules = runner.text(["nsenter", "-t", str(child), "-n", "nft", "list", "table", "inet", main])
    nat_result = runner.run(
        ["nsenter", "-t", str(child), "-n", "nft", "list", "table", "inet", nat],
        check=False,
    )
    nat_rules = nat_result.stdout.strip() if nat_result.returncode == 0 else ""
    return main_rules + ("\n" + nat_rules if nat_rules else "")


def rendered_rules(runner: Runner, config: Path, domain: str) -> str:
    main, nat = _table_names(domain)
    command = (
        'nft -f "$1"; nft list table inet "$2"; '
        'nft list table inet "$3" 2>/dev/null || true'
    )
    return runner.text(["unshare", "--net", "sh", "-ceu", command, "sh", str(config), main, nat])


def verify_plan(root: Path, domain: str, runner: Runner) -> dict[str, Any]:
    plan = build_plan(root, domain, runner)
    destination = Path(f"/etc/argus/argus-{domain}.nft")
    persisted = destination.read_text()
    if persisted != plan["rendered"]:
        raise FirewallOperationError("persisted firewall differs from the deterministic plan")
    with tempfile.TemporaryDirectory(prefix="argus-firewall-verify-") as directory:
        candidate = Path(directory) / "candidate.nft"
        candidate.write_text(plan["rendered"])
        expected = rendered_rules(runner, candidate, domain)
    live = normalized_rules(runner, int(plan["childPid"]), domain)
    if live != expected:
        raise FirewallOperationError("live firewall differs from persisted deterministic policy")
    if 'iifname "br-*"' in live or 'oifname "br-*"' in live:
        raise FirewallOperationError("wildcard bridge forwarding remains installed")
    probes = probe_connectivity(root, plan, runner)
    if probes["result"] != "pass":
        raise FirewallOperationError("sandbox connectivity probe matrix failed")
    return {
        "schemaVersion": 1,
        "domain": domain,
        "verified": True,
        "planDigest": plan["planDigest"],
        "mappingDigest": plan["mappingDigest"],
        "policyDigest": plan["policyDigest"],
        "persistedDigest": _sha256_text(persisted),
        "liveRulesDigest": _sha256_text(live),
        "wildcardBridgeRule": False,
        "connectivityProbes": {
            key: value for key, value in probes.items() if key != "checks"
        },
    }


def _safe_backup(path: Path) -> None:
    metadata = os.lstat(path)
    if metadata.st_uid != 0 or not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o600:
        raise FirewallOperationError("firewall backup ownership or mode is unsafe")


def apply_plan(root: Path, domain: str, expected_digest: str, runner: Runner) -> dict[str, Any]:
    if os.geteuid() != 0:
        raise FirewallOperationError("firewall apply requires root")
    plan = build_plan(root, domain, runner)
    if expected_digest != plan["planDigest"]:
        raise FirewallOperationError("firewall plan digest is stale or mismatched")
    destination = Path(f"/etc/argus/argus-{domain}.nft")
    metadata = os.lstat(destination)
    if metadata.st_uid != 0 or not stat.S_ISREG(metadata.st_mode) or destination.is_symlink():
        raise FirewallOperationError("persisted firewall ownership is unsafe")
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup_dir = Path("/var/lib/argus/firewall-remediation") / domain / stamp
    backup_dir.mkdir(parents=True, mode=0o700)
    os.chmod(backup_dir, 0o700)
    backup = backup_dir / destination.name
    shutil.copy2(destination, backup)
    os.chown(backup, 0, 0)
    os.chmod(backup, 0o600)
    _safe_backup(backup)
    with tempfile.NamedTemporaryFile(
        mode="w",
        prefix=f".{destination.name}.",
        dir=destination.parent,
        delete=False,
    ) as handle:
        handle.write(plan["rendered"])
        handle.flush()
        os.fsync(handle.fileno())
        candidate: Path | None = Path(handle.name)
    try:
        assert candidate is not None
        os.chown(candidate, 0, 0)
        os.chmod(candidate, 0o644)
        runner.run(["nsenter", "-t", str(plan["childPid"]), "-n", "nft", "-c", "-f", str(candidate)])
        rules_before = normalized_rules(runner, int(plan["childPid"]), domain)
        runner.run(["nsenter", "-t", str(plan["childPid"]), "-n", "nft", "-f", str(candidate)])
        try:
            os.replace(candidate, destination)
            candidate = None
            verification = verify_plan(root, domain, runner)
        except BaseException:
            shutil.copyfile(backup, destination)
            os.chown(destination, 0, 0)
            os.chmod(destination, 0o644)
            runner.run(["nsenter", "-t", str(plan["childPid"]), "-n", "nft", "-f", str(backup)])
            if normalized_rules(runner, int(plan["childPid"]), domain) != rules_before:
                raise FirewallOperationError("automatic firewall restore did not match pre-apply rules")
            raise
    finally:
        if candidate is not None and candidate.exists():
            candidate.unlink()
    return {**verification, "applied": True, "backup": str(backup)}


def rollback(root: Path, domain: str, backup: Path, runner: Runner) -> dict[str, Any]:
    if os.geteuid() != 0:
        raise FirewallOperationError("firewall rollback requires root")
    resolved_backup = backup.resolve(strict=True)
    approved_root = (Path("/var/lib/argus/firewall-remediation") / domain).resolve()
    if approved_root not in resolved_backup.parents:
        raise FirewallOperationError("firewall backup path is outside the approved root")
    _safe_backup(resolved_backup)
    child = rootless_child_pid(domain, runner)
    runner.run(["nsenter", "-t", str(child), "-n", "nft", "-c", "-f", str(resolved_backup)])
    destination = Path(f"/etc/argus/argus-{domain}.nft")
    destination_metadata = os.lstat(destination)
    if (
        destination_metadata.st_uid != 0
        or not stat.S_ISREG(destination_metadata.st_mode)
        or destination.is_symlink()
    ):
        raise FirewallOperationError("persisted firewall ownership is unsafe")
    current = destination.read_bytes()
    with tempfile.NamedTemporaryFile(prefix=f".{destination.name}.", dir=destination.parent, delete=False) as handle:
        candidate: Path | None = Path(handle.name)
    try:
        assert candidate is not None
        shutil.copyfile(resolved_backup, candidate)
        os.chown(candidate, 0, 0)
        os.chmod(candidate, 0o644)
        runner.run(["nsenter", "-t", str(child), "-n", "nft", "-f", str(candidate)])
        try:
            os.replace(candidate, destination)
            candidate = None
        except BaseException:
            with tempfile.NamedTemporaryFile(prefix="argus-firewall-current-", delete=False) as restore_handle:
                restore_handle.write(current)
                restore_path = Path(restore_handle.name)
            try:
                runner.run(["nsenter", "-t", str(child), "-n", "nft", "-f", str(restore_path)])
            finally:
                restore_path.unlink(missing_ok=True)
            raise
    finally:
        if candidate is not None and candidate.exists():
            candidate.unlink()
    if destination.read_bytes() != resolved_backup.read_bytes():
        raise FirewallOperationError("firewall rollback persisted digest does not match")
    expected = rendered_rules(runner, resolved_backup, domain)
    live = normalized_rules(runner, child, domain)
    if live != expected:
        raise FirewallOperationError("firewall rollback live rules do not match the backup")
    return {
        "schemaVersion": 1,
        "domain": domain,
        "rolledBack": True,
        "backup": str(resolved_backup),
        "persistedDigest": "sha256:" + hashlib.sha256(destination.read_bytes()).hexdigest(),
        "liveRulesDigest": _sha256_text(live),
    }
