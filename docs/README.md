# Argus Documentation Paths

Use this index to distinguish current operating contracts from milestone-era
evidence. Historical documents remain immutable context; an address, command,
or branch in them is not current guidance unless a current document repeats it.

## Operator

- [`OPERATIONS.md`](OPERATIONS.md) — current commands and private dashboard URL discovery.
- [`ARGUS_M5_PHASE1_RUNBOOK.md`](ARGUS_M5_PHASE1_RUNBOOK.md) — current private control-plane deployment and recovery.
- [`DASHBOARD_RUNTIME.md`](DASHBOARD_RUNTIME.md) — generated assets and runtime-state boundaries.
- [`TAILSCALE_ACCESS_STANDARD.md`](TAILSCALE_ACCESS_STANDARD.md) — private tailnet route safety contract.
- [`BACKUP_AND_RESTORE.md`](BACKUP_AND_RESTORE.md) — current backup and restore entry point.
- [`RUNBOOKS/sandbox-firewall-remediation.md`](RUNBOOKS/sandbox-firewall-remediation.md) — exact sandbox network policy plan/apply/verify/rollback.
- [`RUNBOOKS/host-storage-disk.md`](RUNBOOKS/host-storage-disk.md) — D031 encrypted cold-storage disk: layout, alert install, unlock, key changes, retirement.
- [`RUNBOOKS/emergency-rollback.md`](RUNBOOKS/emergency-rollback.md) — pre-change snapshot and rollback for bad merges, deploy pins, wedged agents, M1 corruption, key loss, and lockouts.
- [`RUNBOOKS/d030-rehome.md`](RUNBOOKS/d030-rehome.md) — D030 phases 4–5: re-home kadath and hastur from the staging cell to prod.
- [`RUNBOOKS/hastur-release.md`](RUNBOOKS/hastur-release.md) — release a new Hastur version: import, pin, refresh, verify, rollback.
- [`RUNBOOKS/d030-phase2-cell-reset.md`](RUNBOOKS/d030-phase2-cell-reset.md) — D030 phase 2: give prod its own cell helpers, then reset the sandbox cell.
- [`RUNBOOKS/rootless-data-root-gid-recovery.md`](RUNBOOKS/rootless-data-root-gid-recovery.md) — bounded primary-GID drift audit, migration, verification, and rollback.

## Contributor

- [`PR_WORKFLOW.md`](PR_WORKFLOW.md) — current `main`-based P0 branch and PR contract.
- [`DEV_ENV_PROTOCOL.md`](DEV_ENV_PROTOCOL.md) — edit on the Mac, build, test and preview in personal-sandbox on the server (`scripts/argus-dev`, D029).
- [`DEV_SANDBOX_THREAT_MODEL.md`](DEV_SANDBOX_THREAT_MODEL.md) — threat model and rollback for D029 dev runs.
- [`CONCORDANCE_PUBLIC_ROUTE.md`](CONCORDANCE_PUBLIC_ROUTE.md) — D032 Concordance archive public route: threat model, stages and rollback.
- [`CONCORDANCE_EDITOR_EGRESS.md`](CONCORDANCE_EDITOR_EGRESS.md) — D033 Concordance editor login egress: threat model and rollback.
- [`ARGUS_PUBLIC_STATUS.md`](ARGUS_PUBLIC_STATUS.md) — D035 public, sanitized status page at argus.nodens.dev: threat model, plan and rollback.
- [`ARGUS_CONTROL_ROUTE.md`](ARGUS_CONTROL_ROUTE.md) — D036 control panel at arguscontrol.nodens.dev behind Cloudflare Access and Argus sign-in: threat model, plan and rollback.
- [`ARGUS_OPERATOR_ROUTE.md`](ARGUS_OPERATOR_ROUTE.md) — D034 read-only dashboard behind Cloudflare Access (superseded by D035): listener, socket and rollout record.
- [`CONCORDANCE_EDITOR.md`](CONCORDANCE_EDITOR.md) — Concordance editor staging and prod workloads: shape, host setup, first release.
- [`TRUST_SPLITS.md`](TRUST_SPLITS.md) — D030 sandbox, staging and prod splits: threat model, phases and rollback.
- [`SERVER_SIM.md`](SERVER_SIM.md) — the `oreochiserver-sim` rehearsal machine for Argus's own installers.
- [`ARGUS_ISSUE_REMEDIATION_PLAN.md`](ARGUS_ISSUE_REMEDIATION_PLAN.md) — approved implementation sequence and critique loop.
- [`CODEX_TASKS.md`](CODEX_TASKS.md) — task prompts where still linked by a current issue.
- [`ACCEPTANCE_SUMMARIES.md`](ACCEPTANCE_SUMMARIES.md) — redacted PR evidence contract.
- [`CORE_BOUNDARY.md`](CORE_BOUNDARY.md) — deterministic, no-AI core and replay contract.

Use Python 3.14 and run the same complete, non-root check used by CI:

```bash
./scripts/argus-check
```

Plain `python3 -m unittest discover` also collects the complete suite. Platform
skips are explicit; local/macOS success never substitutes for server evidence.

## Architecture

- [`ARGUS_V1_DECISIONS.md`](ARGUS_V1_DECISIONS.md) — accepted decisions and trust boundaries.
- [`ARGUS_M5_OPERATIONS_CONTROL_PLANE.md`](ARGUS_M5_OPERATIONS_CONTROL_PLANE.md) — current private operations architecture.
- [`ARGUS_M5_TOPOLOGY_UI.md`](ARGUS_M5_TOPOLOGY_UI.md) — topology and operator-state contract.
- [`ARGUS_ISSUE_REMEDIATION_PLAN.md`](ARGUS_ISSUE_REMEDIATION_PLAN.md) — deterministic evidence, discovery, migration, and optional companion boundaries.

## Historical Record

The following families are retained for audit history and are not current
operator instructions:

- `ARGUS_M0_*` through `ARGUS_M4_*`
- `ARGUS_P1.md` through `ARGUS_P2.md`
- `P1_*` through `P6_*` baseline, closeout, and phase evidence
- [`ARCHITECTURE.md`](ARCHITECTURE.md), [`ACCEPTANCE.md`](ACCEPTANCE.md), and
  [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md) as the original P0 package
- [`DASHBOARD_AND_API.md`](DASHBOARD_AND_API.md) as the retired direct-route and
  browser-token dashboard contract

When historical evidence must be reproduced, open a linked issue and restate the
safe current command in that issue or PR. Never treat local/macOS output as
`oreochiserver` evidence.
