# P0 PR Workflow

Every Argus P0 plan, phase, and task lands through a pull request.

## Branches

- Keep `main` as the reviewed source of truth.
- Create one branch per P0 task or tightly coupled phase.
- Use branch names like `p0/01-discovery`, `p0/02-base-layout`, or `p0/07-dashboard-generator`.
- Do not commit phase work directly to `main`.

## Current remediation integration line

- Base every current remediation branch on the latest reviewed `main` and target
  its PR to `main`.
- The P0 PR guard rejects PRs whose base is neither `main` nor a branch whose
  name contains `wave2` (the wave2 integration line, e.g. `integration/wave2`,
  and PRs stacked on wave2 branches).
- Rebase or merge the latest `main` only after the preceding remediation PR
  lands; do not use stale milestone branches as current evidence.

### Historical M0-M4 workflow

The former protected `argus` integration line and `argus-m<N>-complete` tags are
historical M0-M4 delivery records. They remain available for audit archaeology,
but no new remediation branch or PR targets `argus`.

## Issues

- Track P0 work in the `P0` milestone.
- Each PR should close exactly one task issue when practical.
- If a PR must cover more than one issue, explain why in the PR body.
- If a task must run on `oreochiserver`, do not substitute Mac discovery or local laptop state.

## Commits

- Keep commits bisectable and phase-scoped.
- Use the commit message from `docs/CODEX_TASKS.md` when a task specifies one.
- Do not commit secrets, `.env` files, runtime data, workload source, backups, or token material.
- Do not squash unrelated phases together.

## Required PR Checks

Every PR body must state:

- linked P0 issue
- phase or task number
- whether the work was run on `oreochiserver`
- commands used for verification
- safety confirmation that no public exposure was enabled
- secrets confirmation that no sensitive material was printed or committed
- exactly one acceptance-summary disposition: attach the emitted three-run row,
  or mark it N/A and explain why in Notes for docs/local-only work

For server-required tasks, verification must come from `oreochiserver` unless the PR is only changing documentation or templates.

## Safety Gates

P0 PRs must not:

- enable Tailscale Funnel
- start or enable Cloudflare tunnels, or create DNS records, other than for the D027, D032, D035 and D036 routes
- open router ports
- expose the dashboard, control API, Docker socket, PostgreSQL, or workload internals publicly (exceptions: D035's sanitized status page, only for the fields it lists, and D036's control panel, only behind Cloudflare Access and the Argus sign-in)
- restart services unless the task explicitly allows it and the PR documents the command

Cloudflare work is plan-only except for the routes authorized by D027 (`docs/NODENS_PUBLIC_ROUTE.md`), D032 (`docs/CONCORDANCE_PUBLIC_ROUTE.md`), D035 (`docs/ARGUS_PUBLIC_STATUS.md`) and D036 (`docs/ARGUS_CONTROL_ROUTE.md`), all in `docs/ARGUS_V1_DECISIONS.md`. A PR that changes one of those routes replaces the three exposure confirmations (tunnel, DNS, public route) with that route's exact line, which the PR guard checks; Funnel and router-port confirmations stay mandatory:

```text
- [x] Approved public route under D027: nodens-production at nodens.dev and www.nodens.dev through a named Cloudflare tunnel; no other workload, hostname or tunnel.
- [x] Approved public route under D032: concordance-archive at concordance.nodens.dev through the D027 named Cloudflare tunnel; no other workload, hostname or tunnel.
- [x] Approved public status route under D035: sanitized Argus status page at argus.nodens.dev through the D027 named Cloudflare tunnel; read-only, no sign-in, no operations; no other hostname or tunnel.
- [x] Approved control route under D036: Argus control panel at arguscontrol.nodens.dev behind Cloudflare Access and Argus sign-in through the D027 named Cloudflare tunnel; no other hostname or tunnel.
```

Caddy changes must be backed up and validated before reload.

## Merge Rule

Merge only after:

1. the PR template is complete
2. JSON validates where JSON changed
3. scripts run without printing secrets
4. server-required evidence is attached for server tasks
5. the diff matches the task scope

If a task cannot be verified safely, leave the PR open and document the blocker.
