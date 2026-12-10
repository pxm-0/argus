from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import argus_sandbox_firewall as module  # noqa: E402


class FakeRunner(module.Runner):
    def __init__(self, *, unknown_link: bool = False) -> None:
        self.unknown_link = unknown_link

    def text(self, command: list[str]) -> str:
        joined = " ".join(command)
        if "network ls -q" in joined:
            return "a" * 64
        if "network inspect" in joined:
            return json.dumps(
                [
                    {
                        "Name": "alpha_default",
                        "Driver": "bridge",
                        "Id": "a" * 64,
                        "Labels": {
                            "com.docker.compose.project": "alpha",
                            "com.docker.compose.network": "default",
                        },
                        "Options": {},
                    }
                ]
            )
        if command[:4] == ["nsenter", "-t", "123", "-n"] and "link" in command:
            links = [{"ifname": "br-aaaaaaaaaaaa"}]
            if self.unknown_link:
                links.append({"ifname": "br-bbbbbbbbbbbb"})
            return json.dumps(links)
        if " ps -q" in joined:
            return "container-id"
        if " inspect container-id" in joined:
            return json.dumps(
                [
                    {
                        "Config": {
                            "Labels": {
                                "com.docker.compose.project": "alpha",
                                "com.docker.compose.service": "web",
                            }
                        },
                        "State": {"Pid": 456},
                        "NetworkSettings": {
                            "Networks": {
                                "preserved-name": {
                                    "IPAddress": "172.18.0.2",
                                    "NetworkID": "a" * 64,
                                }
                            }
                        },
                    }
                ]
            )
        raise AssertionError(command)


class ProbeRunner(module.Runner):
    def __init__(self, *, allow_cross_project: bool = False) -> None:
        self.allow_cross_project = allow_cross_project

    def run(self, command: list[str], *, check: bool = True, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        pid = command[2]
        program = command[-1]
        own_address = {"101": "172.18.0.2", "102": "172.19.0.2", "202": "172.19.0.2"}[pid]
        reachable = own_address in program or self.allow_cross_project
        return subprocess.CompletedProcess(command, 0 if reachable else 1, "", "")


# (project, compose network, network id char, interface, service, address, pid)
# D030 phases 4-5: the accepted cutover projects (hastur, kadath-live) run in the prod cell.
SANDBOX = [
    ("hastur", "default", "a", "argus-hastur", "argus-ingress", "172.18.0.2", 101),
    ("kadath-live", "default", "b", "argus-kadath", "argus-ingress", "172.19.0.2", 102),
]
STAGING = ("nodens-staging", "internal", "d", "argus-ndns-stg", "nodens", "172.21.0.2", 104)
PRODUCTION = ("nodens-production", "internal", "e", "argus-ndns-prd", "nodens", "172.21.0.2", 104)
# The pre-#354 personal-sandbox policy (retired nodens removed), now rendered for the prod cell.
INSTALLED_POLICY = """destroy table inet argus_personal_managed
table inet argus_personal_managed {
  chain input { type filter hook input priority filter; policy drop; iifname "lo" accept; }
  chain forward {
    type filter hook forward priority filter; policy drop;
    iifname "argus-hastur" oifname "argus-hastur" accept;
    iifname "argus-kadath" oifname "argus-kadath" accept;
    iifname "argus-hastur" oifname "tap0" ip daddr 10.0.2.3 udp dport 53 ct state new,established accept;
    iifname "argus-hastur" oifname "tap0" ip daddr 10.0.2.3 tcp dport 53 ct state new,established accept;
    iifname "argus-hastur" oifname "tap0" tcp dport 443 ct state new,established accept;
    iifname "tap0" oifname "argus-hastur" ct state established,related accept;
  }
  chain output { type filter hook output priority filter; policy drop; oifname "lo" accept; }
}
destroy table inet argus_personal_managed_nat
table inet argus_personal_managed_nat {
  chain postrouting {
    type nat hook postrouting priority srcnat; policy accept;
    iifname "argus-hastur" oifname "tap0" masquerade;
  }
}
"""
STAGING_RULE = '    iifname "argus-ndns-stg" oifname "argus-ndns-stg" accept;\n'
KADATH_STAGING_RULE = '    iifname "argus-kdth-stg" oifname "argus-kdth-stg" accept;\n'
# Every checked-in typed project's own-traffic rule, rendered whether or not it runs.
TYPED_RULES = KADATH_STAGING_RULE + STAGING_RULE
# Every deploy-enabled project in personal-managed gets its bridge rule.
CROP_PROD_RULE = '    iifname "argus-crop-prd" oifname "argus-crop-prd" accept;\n'
CCDA_PROD_RULE = '    iifname "argus-ccda-prd" oifname "argus-ccda-prd" accept;\n'
NDNS_PROD_RULE = '    iifname "argus-ndns-prd" oifname "argus-ndns-prd" accept;\n'
PROD_RULE = CROP_PROD_RULE + CCDA_PROD_RULE + NDNS_PROD_RULE
HASTUR_RULE = '    iifname "argus-hastur" oifname "argus-hastur" accept;\n'


def with_prod_rules(policy: str) -> str:
    # Forward rules render sorted by bridge name.
    policy = policy.replace(HASTUR_RULE, CROP_PROD_RULE + CCDA_PROD_RULE + HASTUR_RULE, 1)
    return policy.replace('"argus-kadath" accept;\n', '"argus-kadath" accept;\n' + NDNS_PROD_RULE, 1)


def without_editor(rendered: str) -> str:
    # The editor's rules (two bridges, D033 egress) are asserted by TypedEgressTests.
    return "".join(line for line in rendered.splitlines(keepends=True) if "argus-ccde-prd" not in line and "argus-ccde-idp" not in line)


class RuntimeRunner(module.Runner):
    """Docker and namespace inventory for the listed running projects."""

    def __init__(self, projects: list[tuple]) -> None:
        self.projects = projects

    def text(self, command: list[str]) -> str:
        joined = " ".join(command)
        if "network ls -q" in joined:
            return "\n".join(["0" * 64] + [item[2] * 64 for item in self.projects])
        if "network inspect" in joined:
            return json.dumps(
                [{"Name": "bridge", "Driver": "bridge", "Id": "0" * 64}]
                + [
                    {
                        "Name": f"{project}_{network}",
                        "Driver": "bridge",
                        "Id": char * 64,
                        "Labels": {
                            "com.docker.compose.project": project,
                            "com.docker.compose.network": network,
                        },
                        "Options": {"com.docker.network.bridge.name": interface},
                    }
                    for project, network, char, interface, *_rest in self.projects
                ]
            )
        if "link" in command:
            return json.dumps([{"ifname": "tap0"}] + [{"ifname": item[3]} for item in self.projects])
        if " ps -q" in joined:
            return "\n".join(f"c{item[6]}" for item in self.projects)
        if " inspect c" in joined:
            return json.dumps(
                [
                    {
                        "Config": {
                            "Labels": {
                                "com.docker.compose.project": project,
                                "com.docker.compose.service": service,
                            }
                        },
                        "State": {"Pid": pid},
                        "NetworkSettings": {
                            "Networks": {network: {"IPAddress": address, "NetworkID": char * 64}}
                        },
                    }
                    for project, network, char, _interface, service, address, pid in self.projects
                ]
            )
        raise AssertionError(command)


def load_cutover() -> object:
    loader = importlib.machinery.SourceFileLoader(
        "argus_m5_workload_cutover_typed", str(ROOT / "scripts" / "argus-m5-workload-cutover")
    )
    cutover_spec = importlib.util.spec_from_loader(loader.name, loader)
    cutover = importlib.util.module_from_spec(cutover_spec)
    loader.exec_module(cutover)
    return cutover


@mock.patch.object(module, "rootless_child_pid", return_value=123)
class TypedDeployProjectTests(unittest.TestCase):
    NOW = datetime(2026, 11, 10, tzinfo=timezone.utc)

    def plan(self, projects: list[tuple]) -> dict:
        return module.build_plan(ROOT, "personal-managed", RuntimeRunner(projects), now=self.NOW)

    def test_reviewed_config_declares_nodens_staging_as_typed(self, _child: mock.Mock) -> None:
        self.assertEqual(
            {
                "career-ops-staging": {"project": "career-ops-staging", "bridge": "argus-crop-stg"},
                "concordance-archive-staging": {"project": "concordance-archive-staging", "bridge": "argus-ccda-stg"},
                "concordance-editor-staging": {"project": "concordance-editor-staging", "bridge": "argus-ccde-stg"},
                "kadath-staging": {"project": "kadath-staging", "bridge": "argus-kdth-stg"},
                "nodens-staging": {"project": "nodens-staging", "bridge": "argus-ndns-stg"},
            },
            module.typed_projects(ROOT, "personal-sandbox"),
        )
        self.assertEqual({}, module.configured_projects(ROOT, "personal-sandbox"))
        self.assertEqual(
            {"hastur": "hastur", "kadath": "kadath-live"},
            module.configured_projects(ROOT, "personal-managed"),
        )
        # A cutover project left behind in the staging cell is unknown there.
        with self.assertRaisesRegex(module.FirewallOperationError, "projects differ"):
            module.build_plan(ROOT, "personal-sandbox", RuntimeRunner([SANDBOX[0], STAGING]), now=self.NOW)

    def test_nodens_compose_files_pin_their_manifest_bridge(self, _child: mock.Mock) -> None:
        for workload in ("career-ops-staging", "career-ops-production", "concordance-archive-staging", "concordance-archive", "concordance-editor-staging", "concordance-editor", "kadath-staging", "nodens-staging", "nodens-production"):
            manifest = json.loads((ROOT / "workloads" / workload / "manifest.json").read_text())
            bridge = manifest["runtime"]["compose"]["bridge"]
            self.assertLessEqual(len(bridge), 15)
            compose = (ROOT / "workloads" / workload / "source" / "compose.yml").read_text()
            self.assertIn(f"com.docker.network.bridge.name: {bridge}\n", compose, workload)

    def test_cutover_policy_is_byte_identical_to_the_installed_policy(self, _child: mock.Mock) -> None:
        with mock.patch.object(module, "typed_projects", return_value={}):
            self.assertEqual(INSTALLED_POLICY, self.plan(SANDBOX)["rendered"])

    def test_typed_project_adds_only_its_bridge_rule_running_or_not(self, _child: mock.Mock) -> None:
        expected = with_prod_rules(INSTALLED_POLICY)
        absent = self.plan(SANDBOX)
        running = self.plan([*SANDBOX, PRODUCTION])
        self.assertEqual(expected, without_editor(absent["rendered"]))
        self.assertEqual(absent["rendered"], running["rendered"])
        # The typed project never reaches cutover-only inventories or egress.
        self.assertEqual(absent["planDigest"], running["planDigest"])
        self.assertNotIn("nodens-production", {item["project"] for item in running["containers"]})
        self.assertNotIn('"argus-ndns-prd" oifname "tap0"', running["rendered"])
        self.assertEqual({"career-ops-production": "argus-crop-prd", "concordance-archive": "argus-ccda-prd", "concordance-editor": "argus-ccde-prd", "nodens-production": "argus-ndns-prd"}, module.discover_runtime(
            ROOT, "personal-managed", RuntimeRunner([*SANDBOX, PRODUCTION])
        )["typedBridges"])

    def test_unknown_project_is_still_refused(self, _child: mock.Mock) -> None:
        unknown = ("rogue", "default", "e", "argus-rogue", "web", "172.22.0.2", 105)
        with self.assertRaisesRegex(module.FirewallOperationError, "projects differ"):
            self.plan([*SANDBOX, unknown])

    def test_absent_cutover_project_gets_no_rules_and_is_reported(self, _child: mock.Mock) -> None:
        # The sim rehearsal ran nodens-staging with hastur and kadath-live never deployed.
        plan = self.plan([PRODUCTION])
        self.assertEqual({}, plan["configuredProjects"])
        self.assertEqual({"hastur": "hastur", "kadath": "kadath-live"}, plan["absentProjects"])
        self.assertEqual(["concordance-editor"], list(plan["egress"]))
        forward = [line for line in without_editor(plan["rendered"]).splitlines() if line.strip().startswith("iifname") and "masquerade" not in line]
        self.assertEqual(PROD_RULE.splitlines(), forward)
        self.assertIn("policy drop;", plan["rendered"])
        partial = self.plan([SANDBOX[0], PRODUCTION])
        self.assertEqual({"kadath": "kadath-live"}, partial["absentProjects"])
        self.assertNotIn("argus-kadath", partial["rendered"])
        self.assertIn('iifname "argus-hastur" oifname "tap0"', partial["rendered"])
        self.assertNotEqual(plan["planDigest"], partial["planDigest"])

    def test_probe_ignores_retired_and_absent_specs(self, _child: mock.Mock) -> None:
        # SPECS still lists the retired legacy nodens; it must not count as configured inventory.
        specs, _egress = module._sandbox_specs(ROOT)
        self.assertIn("nodens", specs)
        staging_only = self.plan([PRODUCTION])
        self.assertIn(PROD_RULE, without_editor(staging_only["rendered"]))
        result = module.probe_connectivity(ROOT, staging_only, ProbeRunner())
        self.assertEqual(("pass", 0), (result["result"], result["totalChecks"]))
        # Real-server shape: hastur and kadath-live running alongside nodens-production.
        full = self.plan([*SANDBOX, PRODUCTION])
        self.assertEqual(with_prod_rules(INSTALLED_POLICY), without_editor(full["rendered"]))
        services = {str(spec["project"]): str(spec["endpoint_service"]) for spec in specs.values()}
        endpoints = [
            {"project": project, "network": network, "service": services[project], "addresses": [address]}
            for project, network, _char, _iface, _service, address, _pid in SANDBOX
        ]
        result = module.probe_connectivity(ROOT, {**full, "endpoints": endpoints}, ProbeRunner())
        self.assertEqual(("pass", 4), (result["result"], result["totalChecks"]))

    def test_managed_domain_with_only_a_typed_project_gets_its_bridge_rule(self, _child: mock.Mock) -> None:
        production = PRODUCTION
        for projects in ([production], []):
            with self.subTest(running=bool(projects)):
                plan = module.build_plan(ROOT, "personal-managed", RuntimeRunner(projects), now=self.NOW)
                forward = [line.strip() for line in without_editor(plan["rendered"]).splitlines() if line.strip().startswith("iifname")]
                self.assertEqual([line.strip() for line in PROD_RULE.splitlines()], forward)
                self.assertIn("policy drop;", plan["rendered"])
        rogue = ("rogue", "default", "f", "argus-rogue", "web", "172.22.0.2", 106)
        with self.assertRaisesRegex(module.FirewallOperationError, "projects differ"):
            module.build_plan(ROOT, "personal-managed", RuntimeRunner([production, rogue]), now=self.NOW)

    def test_sandbox_cell_with_no_projects_renders_default_deny(self, _child: mock.Mock) -> None:
        plan = module.build_plan(ROOT, "work-sandbox", RuntimeRunner([]), now=self.NOW)
        self.assertIn("policy drop;", plan["rendered"])
        self.assertFalse([line for line in plan["rendered"].splitlines() if line.strip().startswith("iifname")])

    def test_domain_with_no_projects_is_refused(self, _child: mock.Mock) -> None:
        with mock.patch.object(module, "typed_projects", return_value={}), \
                mock.patch.object(module, "configured_projects", return_value={}):
            with self.assertRaisesRegex(module.FirewallOperationError, "no configured projects"):
                module.build_plan(ROOT, "personal-managed", RuntimeRunner([]), now=self.NOW)

    def test_typed_project_on_an_undeclared_bridge_is_refused(self, _child: mock.Mock) -> None:
        unnamed = (*PRODUCTION[:3], "br-dddddddddddd", *PRODUCTION[4:])
        with self.assertRaisesRegex(module.FirewallOperationError, "bridge does not match"):
            self.plan([*SANDBOX, unnamed])

    def test_typed_project_without_a_bridge_declaration_fails_closed(self, _child: mock.Mock) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(ROOT / "config", root / "config")
            shutil.copytree(ROOT / "workloads" / "nodens-staging", root / "workloads" / "nodens-staging")
            manifest_path = root / "workloads" / "nodens-staging" / "manifest.json"
            manifest = json.loads(manifest_path.read_text())
            del manifest["runtime"]["compose"]["bridge"]
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(module.FirewallOperationError, "stable bridge"):
                module.typed_projects(root, "personal-sandbox")

    def test_typed_project_without_a_compose_declaration_fails_closed(self, _child: mock.Mock) -> None:
        for broken in ({"compose": None}, None):
            with self.subTest(runtime=broken), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                shutil.copytree(ROOT / "config", root / "config")
                shutil.copytree(ROOT / "workloads" / "nodens-staging", root / "workloads" / "nodens-staging")
                manifest_path = root / "workloads" / "nodens-staging" / "manifest.json"
                manifest = json.loads(manifest_path.read_text())
                manifest["runtime"] = broken
                manifest_path.write_text(json.dumps(manifest))
                with self.assertRaisesRegex(module.FirewallOperationError, "project identity is invalid"):
                    module.typed_projects(root, "personal-sandbox")

    def test_typed_project_cannot_receive_egress(self, _child: mock.Mock) -> None:
        egress = {"nodens-staging": {"project": "nodens-staging", "resolver": "10.0.2.3", "allow": (("tcp", 443),), "reason": "x"}}
        with self.assertRaises(module.FirewallPolicyError):
            module.render_firewall(
                "personal-sandbox", [], typed_bridges={"nodens-staging": "argus-ndns-stg"}, egress=egress
            )

    def test_cutover_reports_no_drift_while_staging_runs(self, _child: mock.Mock) -> None:
        cutover = load_cutover()
        expected = self.plan(SANDBOX)["rendered"]
        self.assertEqual(with_prod_rules(INSTALLED_POLICY), without_editor(expected))
        with (
            mock.patch.object(cutover, "ROOT", ROOT),
            mock.patch.object(cutover, "FirewallRunner", return_value=RuntimeRunner([*SANDBOX, PRODUCTION])),
            mock.patch.object(cutover.Path, "read_text", return_value=expected),
        ):
            rendered, _child_pid, networks = cutover.resolved_firewall_policy("personal-managed")
            self.assertEqual(expected, rendered)
            self.assertEqual(["hastur", "kadath-live"], [item["project"] for item in networks])
            self.assertFalse(cutover.egress_policy_drift(cutover.SPECS["hastur"]))
        with (
            mock.patch.object(cutover, "ROOT", ROOT),
            mock.patch.object(cutover, "FirewallRunner", return_value=RuntimeRunner([*SANDBOX, PRODUCTION])),
            mock.patch.object(cutover.Path, "read_text", return_value=INSTALLED_POLICY),
        ):
            self.assertTrue(cutover.egress_policy_drift(cutover.SPECS["hastur"]))


class SandboxFirewallTests(unittest.TestCase):
    def test_rootless_child_rejects_host_network_namespace(self) -> None:
        runner = mock.Mock(spec=module.Runner)
        runner.text.side_effect = ["123\n", "456\n"]
        with (
            mock.patch.object(module.pwd, "getpwnam", return_value=mock.Mock()),
            mock.patch.object(module.Path, "read_bytes", return_value=b"--state-dir=/var/lib/argus/personal-sandbox/rootlesskit"),
            mock.patch.object(module.os, "readlink", return_value="net:[1]"),
        ):
            with self.assertRaisesRegex(module.FirewallOperationError, "host network namespace"):
                module.rootless_child_pid("personal-sandbox", runner)

    def test_configured_projects_uses_active_canonical_inventory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            (root / "config" / "workloads.json").write_text(
                json.dumps(
                    {
                        "workloads": [
                            {
                                "id": "alpha",
                                "lifecycle": "active",
                                "runtime": {"composeProject": "alpha-live"},
                                "migration": {"targetTrustDomain": "personal-sandbox"},
                            },
                            {
                                "id": "retired",
                                "lifecycle": "retired",
                                "runtime": {"composeProject": "retired"},
                                "migration": {"targetTrustDomain": "personal-sandbox"},
                            },
                        ]
                    }
                )
            )
            self.assertEqual(
                {"alpha": "alpha-live"},
                module.configured_projects(root, "personal-sandbox"),
            )

    @mock.patch.object(module, "rootless_child_pid", return_value=123)
    @mock.patch.object(module, "configured_projects", return_value={"alpha": "alpha"})
    def test_discovery_resolves_compose_identity_to_exact_live_interface(
        self, _projects: mock.Mock, _child: mock.Mock
    ) -> None:
        observed = module.discover_runtime(ROOT, "personal-sandbox", FakeRunner())
        self.assertEqual("br-aaaaaaaaaaaa", observed["networks"][0]["interface"])
        self.assertEqual("alpha", observed["endpoints"][0]["project"])
        self.assertEqual(456, observed["containers"][0]["pid"])

    @mock.patch.object(module, "rootless_child_pid", return_value=123)
    @mock.patch.object(module, "configured_projects", return_value={"alpha": "alpha"})
    def test_discovery_rejects_unknown_managed_bridge(
        self, _projects: mock.Mock, _child: mock.Mock
    ) -> None:
        with self.assertRaisesRegex(module.FirewallOperationError, "unknown managed bridge"):
            module.discover_runtime(ROOT, "personal-sandbox", FakeRunner(unknown_link=True))

    def test_plan_digest_binds_policy_and_runtime_mapping(self) -> None:
        observed = {
            "childPid": 123,
            "configuredProjects": {"alpha": "alpha"},
            "absentProjects": {},
            "typedBridges": {},
            "typedEgress": {},
            "networks": [
                {"project": "alpha", "network": "default", "networkId": "a" * 64, "interface": "br-aaaaaaaaaaaa"}
            ],
            "endpoints": [
                {"project": "alpha", "network": "default", "service": "web", "addresses": ["172.18.0.2"]}
            ],
            "containers": [],
        }
        with (
            mock.patch.object(module, "discover_runtime", return_value=observed),
            mock.patch.object(module, "active_connectivity", return_value=[]),
            mock.patch.object(module, "declared_egress", return_value={}),
        ):
            first = module.build_plan(ROOT, "personal-sandbox", FakeRunner(), now=datetime(2026, 8, 3, tzinfo=timezone.utc))
            changed = json.loads(json.dumps(observed))
            changed["networks"][0]["networkId"] = "b" * 64
            with mock.patch.object(module, "discover_runtime", return_value=changed):
                second = module.build_plan(ROOT, "personal-sandbox", FakeRunner(), now=datetime(2026, 8, 3, tzinfo=timezone.utc))
        self.assertNotEqual(first["mappingDigest"], second["mappingDigest"])
        self.assertNotEqual(first["planDigest"], second["planDigest"])
        self.assertNotIn("br-*", first["rendered"])

    def test_probe_matrix_checks_own_project_and_every_directed_cross_pair(self) -> None:
        plan = {
            "domain": "personal-sandbox",
            "connectivity": [],
            "configuredProjects": {"alpha": "alpha", "beta": "beta"},
            "containers": [
                {"project": "alpha", "service": "argus-ingress", "pid": 101, "networks": ["default"]},
                {"project": "beta", "service": "argus-ingress", "pid": 202, "networks": ["default"]},
            ],
            "endpoints": [
                {"project": "alpha", "network": "default", "service": "web", "addresses": ["172.18.0.2"]},
                {"project": "beta", "network": "default", "service": "api", "addresses": ["172.19.0.2"]},
            ],
        }
        specs = {
            "alpha": {"project": "alpha", "domain": "personal-sandbox", "endpoint_service": "web", "endpoint_port": 80},
            "beta": {"project": "beta", "domain": "personal-sandbox", "endpoint_service": "api", "endpoint_port": 8080},
        }
        with mock.patch.object(module, "_sandbox_specs", return_value=(specs, mock.Mock())):
            result = module.probe_connectivity(ROOT, plan, ProbeRunner())
            failed = module.probe_connectivity(ROOT, plan, ProbeRunner(allow_cross_project=True))
        self.assertEqual("pass", result["result"])
        self.assertEqual(2, result["ownProjectChecks"])
        self.assertEqual(2, result["crossProjectChecks"])
        self.assertEqual(4, result["passedChecks"])
        self.assertEqual("fail", failed["result"])
        self.assertEqual(2, failed["unexpectedReachability"])

    def test_public_command_help_and_apply_acknowledgement(self) -> None:
        executable = ROOT / "scripts" / "argus-sandbox-firewall"
        help_result = subprocess.run([sys.executable, str(executable), "--help"], text=True, capture_output=True, check=False)
        self.assertEqual(0, help_result.returncode)
        for contract in ("Privilege:", "Prerequisites:", "Source:", "Safety:", "Example:", "Recovery:"):
            self.assertIn(contract, help_result.stdout)
        refused = subprocess.run(
            [sys.executable, str(executable), "--domain", "personal-sandbox", "--apply"],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(3, refused.returncode)
        self.assertIn("--plan-digest", refused.stderr)

        with tempfile.TemporaryDirectory() as directory:
            link = Path(directory) / "argus-sandbox-firewall"
            link.symlink_to(executable)
            linked_help = subprocess.run([str(link), "--help"], text=True, capture_output=True, check=False)
            self.assertEqual(0, linked_help.returncode, linked_help.stderr)


# D033: the editor's control plane on its own egress bridge, the database on the sealed one.
EDITOR = {
    "project": "concordance-editor",
    "bridge": "argus-ccde-prd",
    "egress": {"bridge": "argus-ccde-idp", "service": "control-plane", "reason": "federated login (D033)"},
}
EDITOR_LOGIN = ("concordance-editor", "identity-egress", "f", "argus-ccde-idp", "control-plane", "172.23.0.2", 107)
EDITOR_DB = ("concordance-editor", "private", "9", "argus-ccde-prd", "postgres", "172.24.0.2", 108)
EDITOR_RULES = [
    'iifname "argus-ccde-idp" oifname "argus-ccde-idp" accept;',
    'iifname "argus-ccde-idp" oifname "tap0" ip daddr 10.0.2.3 udp dport 53 ct state new,established accept;',
    'iifname "argus-ccde-idp" oifname "tap0" ip daddr 10.0.2.3 tcp dport 53 ct state new,established accept;',
    'iifname "argus-ccde-idp" oifname "tap0" tcp dport 443 ct state new,established accept;',
    'iifname "tap0" oifname "argus-ccde-idp" ct state established,related accept;',
    'iifname "argus-ccde-idp" oifname "tap0" masquerade;',
    'iifname "argus-ccde-prd" oifname "argus-ccde-prd" accept;',
]
REAL_TYPED_PROJECTS = module.typed_projects


def typed_with_editor(root: Path, domain: str) -> dict:
    result = REAL_TYPED_PROJECTS(root, domain)
    return {**result, "concordance-editor": EDITOR} if domain == "personal-managed" else result


@mock.patch.object(module, "rootless_child_pid", return_value=123)
@mock.patch.object(module, "typed_projects", side_effect=typed_with_editor)
class TypedEgressTests(unittest.TestCase):
    NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)

    def plan(self, projects: list[tuple]) -> dict:
        return module.build_plan(ROOT, "personal-managed", RuntimeRunner(projects), now=self.NOW)

    def test_declared_egress_renders_only_on_its_own_bridge(self, _typed: mock.Mock, _child: mock.Mock) -> None:
        absent = self.plan([*SANDBOX, PRODUCTION])
        running = self.plan([*SANDBOX, PRODUCTION, EDITOR_LOGIN, EDITOR_DB])
        self.assertEqual(absent["rendered"], running["rendered"])
        self.assertEqual(absent["planDigest"], running["planDigest"])
        lines = [line.strip() for line in running["rendered"].splitlines()]
        editor = [line for line in lines if "argus-ccde" in line]
        self.assertEqual(sorted(EDITOR_RULES), sorted(editor))
        # The sealed bridge never reaches the uplink or the egress bridge.
        self.assertFalse([line for line in editor if '"argus-ccde-prd"' in line and "tap0" in line])
        self.assertFalse([line for line in editor if "argus-ccde-prd" in line and "argus-ccde-idp" in line])
        self.assertEqual(
            {"interface": "argus-ccde-idp", "resolver": "10.0.2.3", "allow": (("tcp", 443),), "reason": "federated login (D033)"},
            running["egress"]["concordance-editor"],
        )
        # Everything else renders exactly as before.
        others = "".join(line + "\n" for line in running["rendered"].splitlines() if "argus-ccde" not in line)
        self.assertEqual(with_prod_rules(INSTALLED_POLICY), others)

    def test_another_service_on_the_egress_bridge_is_refused(self, _typed: mock.Mock, _child: mock.Mock) -> None:
        intruder = ("concordance-editor", "identity-egress", "f", "argus-ccde-idp", "postgres", "172.23.0.3", 109)
        with self.assertRaisesRegex(module.FirewallOperationError, "only the declared service"):
            self.plan([*SANDBOX, PRODUCTION, intruder])

    def test_an_undeclared_bridge_is_refused(self, _typed: mock.Mock, _child: mock.Mock) -> None:
        extra = ("concordance-editor", "other", "8", "argus-ccde-xtr", "control-plane", "172.25.0.2", 110)
        with self.assertRaisesRegex(module.FirewallOperationError, "does not match its declaration"):
            self.plan([*SANDBOX, PRODUCTION, extra])


class TypedEgressDeclarationTests(unittest.TestCase):
    DECLARATION = {
        "bridge": "argus-ccde-idp",
        "service": "control-plane",
        "allow": [["tcp", 443]],
        "reason": "federated login (D033)",
    }

    def check(self, workload: str = "concordance-editor", domain: str = "personal-managed", **changes: object) -> dict:
        return module._typed_egress(workload, domain, "argus-ccde-prd", {**self.DECLARATION, **changes})

    def test_the_d033_declaration_is_accepted(self) -> None:
        self.assertEqual(
            {"bridge": "argus-ccde-idp", "service": "control-plane", "reason": "federated login (D033)"}, self.check()
        )

    def test_the_checked_in_editor_declaration_is_valid(self) -> None:
        manifest = json.loads((ROOT / "workloads" / "concordance-editor" / "manifest.json").read_text())
        compose = manifest["runtime"]["compose"]
        result = module._typed_egress("concordance-editor", "personal-managed", compose["bridge"], compose["egress"])
        self.assertEqual("control-plane", result["service"])
        self.assertNotEqual(compose["bridge"], result["bridge"])

    def test_refusals(self) -> None:
        cases = {
            "not authorized by a decision": {"workload": "nodens-production"},
            "only in the prod cell": {"domain": "personal-sandbox"},
            "own stable bridge": {"bridge": "argus-ccde-prd"},
            "allows only HTTPS": {"allow": [["tcp", 443], ["tcp", 80]]},
            "needs a service": {"service": ""},
        }
        for message, change in cases.items():
            with self.subTest(message):
                with self.assertRaisesRegex(module.FirewallOperationError, message):
                    self.check(**change)
        for allow in ([["udp", 443]], [["tcp", 8443]], [], "tcp/443"):
            with self.subTest(allow=allow):
                with self.assertRaisesRegex(module.FirewallOperationError, "allows only HTTPS"):
                    self.check(allow=allow)
        with self.assertRaisesRegex(module.FirewallOperationError, "reviewed contract"):
            module._typed_egress("concordance-editor", "personal-managed", "argus-ccde-prd", {**self.DECLARATION, "port": 80})
        with self.assertRaisesRegex(module.FirewallOperationError, "own stable bridge"):
            self.check(bridge="br-anything")

    def test_renderer_refuses_a_shared_or_uplink_bridge(self) -> None:
        policy = {"resolver": "10.0.2.3", "allow": (("tcp", 443),), "reason": "login"}
        for interface in ("argus-ndns-prd", "tap0"):
            with self.subTest(interface=interface):
                with self.assertRaises(module.FirewallPolicyError):
                    module.render_firewall(
                        "personal-managed",
                        [],
                        typed_bridges={"nodens-production": "argus-ndns-prd"},
                        typed_egress={"concordance-editor": {"interface": interface, **policy}},
                    )


if __name__ == "__main__":
    unittest.main()
