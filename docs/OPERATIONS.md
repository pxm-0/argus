# Current Argus Operator Contract

This is the current command surface. Historical milestone commands remain in
the repository for compatibility and audit archaeology, but they are not public
operator commands and must not substitute for a refused stable command.

The only installed public executable is `argus`. Discover the private route
with `argus dashboard url`; never copy a deployment-specific host or port from
historical evidence.

## Command rules

- `argus` needs Python 3.14; under an older `python3` it exits `2` with
  `unsupported-python` (run it via `mise exec python@3.14 -- argus ...`).
- Human mode writes result data to stdout and diagnostics to stderr.
  `argus status`, `workload list|show`, `estate status|coverage`, `alerts`,
  `smoke status`, `backup freshness` and `operation list|show` print headed
  tables or key/value lines (non-printable evidence text is escaped); other
  commands print `KEY value` lines. A failure prints `ERROR <code>: <message>`,
  `AUTHORITY`/`RETRY_SAFE` and a `NEXT` action on stderr.
- `--json` emits one schema-versioned envelope on stdout:
  `{"ok": true, "schemaVersion": 1, "data": {...}}` or
  `{"ok": false, "schemaVersion": 1, "error": {"code", "message", "nextAction", "authority", "retrySafe"}}`,
  sometimes with the partial report in `data`. Scripts should read `--json`; the human layout is not a stable interface.
- Read-only status and preview commands never mutate.
- A mutation is allowed only at the final typed `apply` or `rollback` boundary
  (or an `api-session` create) after preview, fresh preconditions, and exact
  confirmation.
- A refused or unavailable command means stop. A milestone script is not a
  workaround.

Exit classes are stable: `0` success, `1` internal/check failure, `2` invalid
invocation, `3` safe refusal/precondition, `4` unavailable/transient, and `5`
indeterminate/recovery required.

Health reads (`argus status`, `smoke status`, `backup freshness`, `alerts`)
use the same classes: `3` means the evidence was read and reports degraded
health, `4` means the evidence is missing or unreadable, and `0` means healthy.
The full report is still printed (and in `data` with `--json`) on `3`, so a
script can tell "broken" from "cannot see" by exit code alone. `argus doctor`
exits `3` (`doctor-audit-failed`, failed checks in `data.failedChecks`) when a
deterministic security check fails or the core boundary policy is invalid, `4`
when the audit or policy cannot be read, and `0` otherwise; on `0`, read its
`compatibility` and `nextAction`.

## Dashboard

`local-read-only` — `argus dashboard url`

Prints the configured private HTTPS URL and labels live effective state
unverified. It also fails closed unless Funnel is recorded disabled.

```bash
argus dashboard url
argus dashboard url --json
```

## Estate

`local-read-only` — `argus estate status`

`local-refresh-request` — `argus estate refresh`

`local-read-only` — `argus estate coverage`

Refresh queues an inert, status-addressable request for the D1–D5 coordinator;
it cannot change workload authority. Status and coverage report the last
completed whole-estate reconciliation and an exact `nextAction`: status is the
summary (coverage, blockers, last refresh); coverage adds the per-source
reconciliation table, including any missing or stale source.
Explicitly terminal Docker history (`exited` or `dead`) remains observable but
does not claim current workload authority; an unknown or transitional state
continues to block movement.

```bash
argus estate status --json
argus estate coverage --json
argus estate refresh --json
```

The installed `argus-estate-refresh.service` is the only supported way to run
the timer worker manually, because it uses the pinned `oreo` collector identity
required by peer-authenticated source sockets. Do not invoke its `--timer` mode
with `sudo` directly.

```bash
sudo systemctl start argus-estate-refresh.service
```

### Server collector activation

`server-mutation` — `scripts/argus-collector-deploy`

The D1–D5 collector estate is installed only from the reviewed `/srv/argus`
checkout. It writes one-source, root-owned registry projections and the
reviewed systemd units, creates the dedicated rootful read-only account only if
needed, and then starts a bounded refresh. It never grants a collector access
to a mutation agent, operation ledger, capability issuer, or workload Docker
socket outside its assigned source.

```bash
sudo ./scripts/argus-collector-deploy --preflight
sudo ./scripts/argus-collector-deploy --apply --acknowledge-estate-collectors
sudo ./scripts/argus-collector-deploy --status
```

If the controlled activation must be reversed, use the exact backup path
reported by `--apply`; rollback restores only files and service states captured
by that activation.

```bash
sudo ./scripts/argus-collector-deploy --rollback /var/backups/argus-estate-collectors/<timestamp> --acknowledge-estate-collectors-rollback
```

### Reviewed source materialization

`server-mutation` — `scripts/argus-workload-source-materialize`

Git stores reviewed Compose templates rather than generated runtime sources.
Before an approved workload can run or move, the root-owned materializer
verifies its immutable image, loopback-port contract, health check, and
secret-free fields, then writes the ignored runtime source plus a digest-bound
journal. Do not add a workload's generated `source/` directory to Git.

No active workload currently requires source materialization. The prior
`hello-nginx` materialization is retired; see
[`RETIRED_HELLO_NGINX.md`](RETIRED_HELLO_NGINX.md).

## Workloads

`local-read-only` — `argus workload list`

`local-read-only` — `argus workload show <id>`

These commands return canonical registry identity and sanitized policy state;
they do not expose workload source, secrets, or raw runtime observations.

```bash
argus workload list
argus workload show nodens-staging --json
```

### Workload aliases

Aliases are Mac CLI shorthands for workload IDs, added to `config/workloads.json`
only by reviewed PR (`validate-manifests` refuses duplicates, bad patterns, and
aliases equal to an active or retired ID). The CLI swaps an alias for its
canonical ID before dispatch and prints `<alias> -> <id>` on stderr (not in
`--json` mode); an exact ID always wins. The typed confirmation in `argus op
create` and the workload shortcuts also accepts the workload's own alias. The
server, API, M1, ledgers and logs only ever see canonical IDs, and the
destructive `argus workload retire` needs the exact ID.

| Alias | Workload |
|-------|----------|
| `ks` | `kadath-staging` |
| `ns` | `nodens-staging` |
| `np` | `nodens-production` |

### Reviewed onboarding and admission drift

`scripts/argus-workload-onboard preview` writes only an ignored, digest-bound
review plan. `apply` accepts that exact plan and workload-ID confirmation,
backs up all six canonical files outside Git, and either commits the complete
default-deny candidate or recovers/rolls it back. It never adopts or starts a
discovered runtime, and every generated mutation capability remains denied.

```bash
scripts/argus-workload-onboard preview \
  --id example --name "Example" --kind web-app --runtime docker-compose \
  --compose-project example --realm personal --zone sandbox --stage none \
  --trust-domain personal-sandbox
scripts/argus-workload-onboard apply \
  --plan-digest sha256:<reviewed-digest> --confirm example
```

Onboarding edits only tracked config. After the onboarding PR merges and the
server pulls it, register the workload in private M1 with `sudo argus m1 sync`, then
`sudo argus m1 sync --apply --confirm <plan-digest>`, then `argus m1 verify`
(the legacy `scripts/argus-m1-reconcile-onboarded-workloads` still works). See `docs/ARGUS_M1_AUDIT_ANCHOR.md`.

`scripts/argus-admission-doctor --json` is read-only. By default on the server
it synchronously reuses the existing rootful Docker inventory helper and does
not persist inventory or require a daemon. Supplying both `--database` and
`--registry` selects the normalized observation repository for cross-domain
diagnostics. Explicit pre-onboarding observations may appear only in the
schema-validated `config/argus/runtime-quarantine.json`; those records remain
`admission=denied`, `access=none`, and linked to a disposition issue. The doctor
reports their count without adopting them. Any finding returns exit `1`;
invalid evidence returns exit `2`.

```bash
scripts/argus-admission-doctor --json
```

## Workload retirement

`local-write` — `argus workload retire <id>`

With `--dry-run` it prints the plan and writes nothing. Stage 1 only; it never touches the server. It removes every registry reference
under `config/` and `workloads/<id>/`, records the ID in
`config/argus/retired-workloads.json`, generates `docs/RETIRED_<ID>.md` from
`docs/RETIRED_TEMPLATE.md`, runs `argus check`, and opens a PR with a numbered
server teardown runbook as a comment. Remaining text references (docs, tests,
scripts) are listed for manual review. After merge and teardown, on the server run `sudo argus m1 sync` (preview),
then `sudo argus m1 sync --apply --confirm <plan-digest>`, then
`argus m1 verify`. One confirmed apply also converges a plan that has rows
both missing and drifted (for example a new workload plus a reviewed access
change): it inserts the missing rows, then rewrites drifted rows to the reviewed
config. The legacy `scripts/argus-m1-reconcile-onboarded-workloads` and
`scripts/argus-m1-reconcile-retired-workloads` remain the recovery fallback; the
onboarded one still refuses drift when run on its own.

## Workload moves

`local-read-only` — `argus workload move preview <id>`

`server-read-only` — `argus workload move preflight <id>`

`local-write` — `argus workload move apply <id>`

`server-read-only` — `argus workload move status <id>`

`local-write` — `argus workload move rollback <id>`

Preview and status always name current authority, phase, blockers, and retry
safety, plus the migration ID (or explicit `null` before creation), derived
eligible-target list, and exact status/recovery commands. The current CLI
recomputes the bounded preview against fresh configured-source coverage. `apply`
and `rollback` require exact confirmation but create only a 15-minute inert
dashboard handoff draft; they have no mutation authority and cannot bypass the
private operator session. The draft is written under
`runtime/argus/migration-drafts/` of the checkout that ran the command, so run
`apply` and `rollback` in the server checkout (`/srv/argus`) for the dashboard
to see it; a draft made on a laptop stays on the laptop. Preview, preflight and
status compute the same read-only view and never write; run them on the server,
where the durable migration ledger lives, for a current answer.

The private dashboard recomputes the same preview, requires step-up and the
exact migration phrase, then creates and approves one durable parent. The
coordinator advances its fenced child sequence: source fence, private target
prepare/start/health, desired-route reconciliation, final verification, and—on
a known forward failure—target stop, source restore, and source verification.
An unproven acknowledgement becomes `indeterminate`; it is never retried
automatically. Generic `production.promote` and historical direct-cutover
scripts are deliberately refused.

```bash
argus workload move preview nodens-staging --json
argus workload move preflight nodens-staging --json
argus workload move status nodens-staging --json
```

Do not run an old migration script instead of this workflow.

## Operation API client

`api-session` — `argus op preview <workload> <type>`

`api-session` — `argus op create <workload> <type>`

`api-session` — `argus op show <operation-id>`

`api-session` — `argus op watch <operation-id>`

`api-session` — `argus workload deploy <id>`

`api-session` — `argus workload start <id>`

`api-session` — `argus workload stop <id>`

`api-session` — `argus workload restart <id>`

These use the private dashboard API (URL from `argus dashboard url`, or
`--base-url`) with the same tailnet identity, session, CSRF, Origin and
bootstrap-token plus authenticator-code step-up as the dashboard. The bootstrap
token is read only from `/dev/tty`; with no terminal the command exits 2. The
token is asked once per run: opening the session also steps it up. A `create`
asks again only if step-up expired before approval. On macOS with the
login Keychain item `argus-totp` the CLI computes each authenticator code
itself and waits for the next 30 s code rather than resend a spent one (setup in
`docs/DASHBOARD_ACTIONS.md`). Without that item it prompts `Authenticator code
or recovery code` (blank if TOTP is not enrolled) after each token; a code is
accepted only once, so on a repeat prompt wait for the next 30 s code.
See `docs/RUNBOOKS/operator-session-diagnosis.md`. `create` previews, then
requires the typed workload ID (or `--yes-digest <digest>` matching the
previewed digest; it skips only that typed confirmation, the token prompt and
authentication are still required), then creates, approves and watches to a terminal
state. `create`, `watch` and the workload shortcuts wait at most `--timeout
SECONDS` (default 600) for a terminal state; past it, or after repeated poll
failures, they exit 5 because the outcome is unobserved, not failed. Exit:
succeeded 0; denied/expired 3; failed/rolled-back 4;
indeterminate or unobservable 5. The server binds approval and cancel to the
originating session, so there are no standalone `approve`/`cancel` verbs.
`--base-url` is accepted only for a `*.ts.net` https URL or loopback http.
`op show` and `op watch` also need the token; on the server,
`argus operation show <operation-id>` reads the same operation from the
ledger without it.

```bash
argus op preview nodens-staging workload.deploy --revision sha256:... --json
argus workload deploy nodens-staging --revision sha256:...
```

## Settling an unconfirmed operation

`server-read-only` — `argus operation resolve <id> --outcome ... --reason ...`

`server-mutation` — `argus operation resolve <id> --outcome ... --reason ... --confirm sha256:<digest>`

An operation whose outcome was never confirmed (for example a deploy cut off by a
release install) is recorded as `indeterminate`. It keeps its workload's mutation
slot, so every later deploy, start or stop on that workload is refused with
`workload already has an active mutation`, and the status page shows
"Rollout pending". Check what actually happened first (running image, health), then
record it. The preview prints a plan digest; `--confirm` needs root, the exact
digest, and writes the outcome (`succeeded` or `failed`) plus your reason to the
operation's event log and the audit log. Only an `indeterminate` operation can be
resolved; nothing else about the workload changes.

```bash
argus operation show <id>
sudo argus operation resolve <id> --outcome succeeded --reason "container runs the pinned image, healthy"
sudo argus operation resolve <id> --outcome succeeded --reason "container runs the pinned image, healthy" --confirm sha256:<digest>
```

## M1 state sync

`server-read-only` — `argus m1 sync`

`server-mutation` — `argus m1 sync --apply`

`server-read-only` — `argus m1 verify`

Server-only (root, private state); elsewhere they print the exact `ssh`
command to run. `sudo argus m1 sync` prints a diff-style plan (`+` add, `-`
remove, `~` drift) and a plan digest. `sudo argus m1 sync --apply --confirm
sha256:<digest>` applies it only if the digest matches the freshly recomputed
plan; it replaces both `--acknowledge-*` flags (the legacy scripts remain).
`argus doctor` reports `m1Drift` as a read-only warning.

```bash
sudo argus m1 sync
sudo argus m1 sync --apply --confirm sha256:<digest>
sudo argus m1 verify --json
```

## Alerts, smoke and backup evidence

`server-read-only` — `argus smoke status`

`server-read-only` — `argus backup list`

`server-read-only` — `argus backup freshness`

`server-read-only` — `argus alerts`

Run on the server. `argus smoke status [--last N]` shows the latest scheduled smoke and the capped 30-day history
(with the failed check names); `argus backup list|freshness` reads the snapshot pull directory and
`snapshot-last.json`; `argus alerts` shows what `argus-alert` holds open. Missing or unreadable evidence
exits `4` (unavailable), never as healthy. A failed or stale smoke run, a stale backup source, a stale alert
state (older than two `argus-alert.timer` periods) or an open page alert exits `3`, with the full report
still in `data` (and on stdout in human mode). Backup freshness reports `allFresh`. See `docs/MONITORING.md`.

`server-read-only` — `argus status`

`argus status` is the one read-only "what is broken right now" view. It reuses the readers above plus
`argus doctor`, the operation ledger (anything in flight, failed in the last 24h, or indeterminate) and
`argus estate status`, and prints one row per source with its state (`ok`, `degraded`, `unavailable`), age
and summary. It exits `3` when any source is degraded, otherwise `4` when any source has no evidence, and `0`
only when every source is ok. Off the server most sources are `unavailable`, never healthy.

```bash
argus status
argus status --json
```

## Durable operations

`server-read-only` — `argus operation show <operation-id>`

`server-read-only` — `argus operation list`

Show and list read the compatible operation ledger without migration or writes.
List prints the most recent operations across workloads, newest first
(`--limit`, 1–200, default 20); pass an ID from it to show.
There is no generic recovery command; follow the typed recovery runbook named
by the operation.

```bash
argus operation list --limit 5 --json
argus operation show 00000000-0000-0000-0000-000000000000 --json
```

## Release pins and promotion

`server-mutation` — `argus release import <workload> --image <ref>`

`server-mutation` — `argus release pin <workload> --image <ref>`

`server-mutation` — `argus promote <staging-id> [<production-id>]`

`server-mutation` — `argus keys totp-enroll`

Root-only, TTY-only enrolment of one operator's TOTP second factor; see
`docs/RUNBOOKS/operator-session-diagnosis.md`.

Pin imports the allowlisted digest over `ssh $ARGUS_SSH_HOST sudo -n
$ARGUS_REMOTE_REPO/scripts/argus-image-import` (default `/opt/argus/current`), rewrites only the matching `image:` lines, runs
`argus check`, and opens a PR. Repeat `--image` to pin several services from one build in one PR; each goes to the service whose
current pin names the same repository; `--dry-run` prints the diff only. Promote
defaults the production ID to the staging workload's `promotesTo` (so
`argus promote ns` promotes to `nodens-production`) and
refuses unless `promotesTo` is registered, the two compose files differ only in
name, ingress path (managed or sandbox ingress dir) and secret refs, and a succeeded staging deploy of the image
ID is found in the operations ledger. The ledger is `argus-control` only, so when the local read fails the check runs
`ssh $ARGUS_SSH_HOST sudo -n $ARGUS_REMOTE_REPO/scripts/argus-promote-evidence` (read-only; needs this change pulled on the server); `--skip-evidence-check` bypasses it. Promote carries every service pinned to an allowlisted ref. Neither command deploys; the deploy confirmation is
`deploy <workload> <first 12 hex of the ID>`. See
`docs/ARGUS_M5_WORKLOAD_CUTOVER.md`.

## Doctor and contributor check

`local-read-only` — `argus doctor`

`local-read-only` — `argus check`

Doctor reports repository/deployed revision, supported and deployed operation
ledger and discovery repository schemas (`unavailable` when the local database
is absent), the supported collector protocol, deterministic core-boundary
result, M1 drift, last completed collection (`null` before the first refresh),
compatibility state (`compatible`, `incompatible`, or `unverified`), and exact
next action. It omits credentials, private topology, raw command lines, and payloads.

Check runs the same deterministic validation used by CI and returns only a
sanitized output digest through the stable CLI envelope.

```bash
argus doctor --json
argus check --json
```

## Typed health observer

`argus-typed-health.timer` (every 5 minutes) runs `scripts/argus-typed-health` as the
non-human identity `argus-observer@machine.argus`. For each `lifecycle=active`
workload in a non-legacy trust domain whose manifest allows `health`, it creates and
approves one `health.refresh` through the control API, waits for the terminal state,
appends a `health.observed` audit line and exits non-zero if any is not healthy.
hastur, kadath and nodens stay on the M5 timers. The dashboard health tiles show the
newest finished `health.refresh` in the ledger and fall back to the static
`migration.lastHealthCheck`.

The observer has its own token (`/etc/argus/observer-token`, `root:argus-control`
0640), never the owner bootstrap token, and the API only lets it call
`health.refresh` preview, create, approve and read. One-time operator setup, in order:

1. Create the token without printing it: `sudo sh -c 'umask 037; head -c 32 /dev/urandom | base64 | tr -d "=+/\n" > /etc/argus/observer-token'; sudo chown root:argus-control /etc/argus/observer-token`.
2. Add `{"tailnetLogin": "argus-observer@machine.argus", "role": "owner", "enabled": true}`
   to `/etc/argus/operators.json` (the session store has one role; the API restricts
   this login by identity).
3. `sudo install` the two units from `systemd/`, `sudo systemctl daemon-reload`,
   `sudo systemctl enable --now argus-typed-health.timer`, and restart
   `argus-control-api` and `argus-operation-worker`.

`operation.finished` audit lines (operationId, workloadId, state, errorClass) are
written by the worker; the estate-refresh runner prunes status files to the newest 720
plus the newest per UTC day for 30 days.

## Compatibility aliases

The dispatcher currently maps these aliases with an explicit deprecation notice:

- `argus workloads` → `argus workload list`
- `argus health` → `argus estate status`
- `argus migration-plan <id>` → `argus workload move preview <id>`

Repository-relative scripts under `scripts/` are compatibility internals. When
a historical runbook must be reproduced, open a linked issue and restate the
safe current command, privilege, evidence, and recovery contract first.
