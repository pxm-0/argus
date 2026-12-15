# Argus V1 Decision and Viability Log

- **Status:** Accepted architecture decisions
- **Date:** 2026-07-14
- **Architecture issue:** [#130](https://github.com/pxm-0/argus/issues/130)
- **Draft PR:** [#136](https://github.com/pxm-0/argus/pull/136)

## Logging Boundary

This repository is public. This log records decisions, generalized conclusions, evidence gaps, and follow-up issues. It must not contain credentials, tokens, environment files, raw logs, private source, workload data, backups, addresses, ports, secret paths, sensitive topology details, or active containment weaknesses that would improve reconnaissance.

Server evidence is collected read-only unless a linked `server-required` issue explicitly authorizes a change. A statement is not treated as verified when the required privileged evidence was unavailable.

## Decisions

### D001: Keep ownership, operating class, and release maturity independent

**Decision:** Model `realm`, `zone`, and `stage` as separate fields.

```text
realm: unclassified | personal | work
zone: legacy | sandbox | managed
stage: none | dev | staging | production
```

**Reason:** Work/personal and sandbox/deployment are independent boundaries. Combining them into environment names makes policy inconsistent and cannot represent managed development separately from ad hoc experiments.

**Constraint:** `unclassified` is allowed only with `zone: legacy`. Sandbox and legacy use `stage: none`. Managed environments require a classified realm and a managed stage.

### D002: Quarantine current resources before classification

**Decision:** Import current resources into `legacy-rootful` as `legacy-unclassified`, not automatically into `lab`.

**Reason:** Current runtime state contains unclassified resources and violations of target containment controls. Calling it `lab` would turn uncertainty into a false maturity claim.

**Follow-up:** [#131](https://github.com/pxm-0/argus/issues/131)

### D003: Use four target trust domains

**Decision:** Target these enforced runtime cells:

```text
personal-sandbox
personal-managed
work-sandbox
work-managed
```

**Reason:** Both ownership and operational maturity require containment. A shared sandbox would allow work and personal credentials or data to mix. A shared managed runtime would weaken the same boundary for durable deployments.

**Follow-up:** [#133](https://github.com/pxm-0/argus/issues/133)

### D004: Use rootless runtime separation on the current host

**Decision:** Give each target trust domain its own Unix identity, rootless Docker daemon, socket, network namespace, host-firewall policy, egress allowlist, storage root, networks, volumes, credentials, routes, backup scope, and systemd units.

**Reason:** The host already has rootless Docker tooling and sufficient baseline capacity. Hardware virtualization is not currently available to the operating system.

**Trust ceiling:** This contains ordinary container, application, credential, network, and per-domain Docker-daemon failures. It does not protect domains from host-root access, a host-kernel compromise, physical access, or host failure.

### D005: Keep the central control plane off raw domain Docker sockets

**Decision:** Domain-local collectors emit normalized observations. Separately authenticated, narrowly scoped domain agents perform approved operations. The central Argus process mounts zero trust-domain Docker sockets and holds no domain capability-signing key.

**Reason:** A central process with unrestricted access to all runtime sockets would collapse the trust-domain boundary it is supposed to enforce.

**Compatibility:** Health, sanitized logs, restart, backup, access, rollback, preview, confirmation, and audit remain available through constrained agent operations.

### D006: Implement two views as three deployments

**Decision:** Ship:

1. a private live operator deployment;
2. a private no-route portfolio mirror;
3. a public static portfolio deployment.

**Reason:** View-only behavior must be architectural. Hiding operator controls in the same live application would leave private data and mutation code inside the public trust boundary.

### D007: Export an allowlisted immutable public artifact

**Decision:** Generate the portfolio from an explicit public snapshot schema. Validate the exact immutable artifact in the no-route mirror, then promote the same digest to the public origin.

**Reason:** A denylist scrub can miss newly added private fields. A live API creates an ongoing path back to the operator estate. Rebuilding after mirror validation breaks artifact provenance.

**Excluded categories:** Internal hostnames, addresses, ports, paths, logs, audit actors, security findings, backup locations, credentials, private project names, and live resource identifiers.

**Follow-up:** [#134](https://github.com/pxm-0/argus/issues/134)

### D008: Give the public origin one ingress route and no return route

**Decision:** The portfolio needs one public route to serve static assets. It has no control API, live Argus client, shared volume, shared secret, or network path back to the primary host or a workload trust domain.

**Requirement:** Host the static portfolio independently so it remains available during home-server downtime and creates no public ingress dependency on the operator host.

### D009: Treat compliance as evidence, not certification

**Decision:** Argus reports whether named controls are declared and observed as effective. It does not claim regulatory, contractual, or third-party certification without a configured standard and independent assessment.

**Reason:** Same-host controls can produce useful audit evidence while still sharing host-root, kernel, hardware, and physical trust.

### D010: Migrate one workload at a time

**Decision:** Classify and move workloads only after the containment baseline, trust-domain model, and target runtime exist. Preserve logical Compose and volume identity while recording the new physical volume and runtime mapping.

**Reason:** Stateful workloads require copy, validate, cut over, health check, and rollback. A big-bang rehome would mix infrastructure redesign with application recovery risk.

**Follow-up:** [#135](https://github.com/pxm-0/argus/issues/135)

### D011: Use SQLite behind a repository boundary

**Decision:** Use SQLite as the canonical Argus V1 entity store. Existing JSON registries remain migration inputs and compatibility outputs. All model consumers use a storage-neutral repository interface.

**Reason:** Argus needs transactions, constraints, indexed relationship queries, and atomic reconciliation. SQLite fits the single-host scope, requires no exposed database service, and is available through Python's standard library on the target host.

**Follow-up:** [#132](https://github.com/pxm-0/argus/issues/132)

### D012: Enforce network isolation outside Docker

**Decision:** Rootless Docker and separate Docker networks are not treated as an inter-domain firewall. Every trust domain receives a network namespace and host-firewall policy that denies host, LAN, Tailscale, legacy-runtime, and cross-domain destinations unless explicitly allowlisted. Host-published ports are prohibited except for approved ingress targets.

**Reason:** Containers attached to separate daemons can still attempt to reach host and routed network addresses. The trust boundary must be enforced where traffic crosses the host network stack.

**Follow-up:** [#133](https://github.com/pxm-0/argus/issues/133)

### D013: Make resource separation non-waivable

**Decision:** A graph relationship records topology but never grants access. Docker sockets, credentials, bind mounts, volumes, and Docker networks cannot cross personal/work or sandbox/managed trust domains. Cross-domain dependencies use only explicitly approved service protocols through authenticated gateways with least-privilege identities.

**Reason:** Allowing generic policy approval to waive resource isolation would collapse the boundary and make compliance evidence meaningless.

### D014: Fail mutations closed

**Decision:** Deny mutations when policy, canonical state, agent authorization, evidence freshness, observation completeness, reconciliation, or durable audit persistence is unavailable, malformed, stale, mismatched, or timed out.

**Break glass:** Recovery uses a separately authorized command that durably writes intent before execution and appends outcome afterward. Reconciliation closes abandoned or indeterminate intent after a crash. Break glass cannot bypass non-waivable isolation or public-exposure rules.

### D015: Use a single-writer journaled store cutover

**Decision:** The repository adapter remains the only writer while JSON is authoritative. Every mutation uses a crash-atomic write-ahead record, synced atomic JSON replacement, and durable commit marker. Recovery reconciles transaction IDs idempotently. The adapter imports a snapshot into shadow SQLite, replays the journal, validates record and semantic parity, pauses writes for a final replay, and atomically switches the adapter. JSON becomes generated read-only compatibility output after cutover.

**Reason:** Independent writers or an undefined dual-write period could lose mutations or make declared and effective state disagree during migration.

**Rollback:** Retain the snapshot and journal through the rollback window and verify parity before reopening writes on either backend.

### D016: Constrain the management plane and agent protocol

**Decision:** Run Argus management in its own trust domain. The central process has no raw runtime sockets, arbitrary shell transport, or long-lived domain mutation credentials. Each operation uses a short-lived, domain-scoped capability bound to the actor, target, operation, expected state revision, policy version, preview digest, approval digest, nonce, and expiry.

**Agent enforcement:** The domain-local agent authenticates the capability, rejects replay, re-evaluates local policy, enforces idempotency, accepts only typed operations, and redacts output. A credential issued for one domain cannot operate another.

### D017: Require identity-backed mutation approval

**Decision:** The current bearer token remains a temporary legacy compatibility mechanism only. It cannot authorize trust-domain operations, portfolio publication, or compliance-grade approvals. Domain mutations require an identity-backed operator session, sensitive-operation re-authentication, and short-lived domain credentials with rotation and revocation.

**Reason:** A shared bearer token cannot provide actor attribution or safe authority across work and personal domains.

### D018: Fence stateful workload migration

**Decision:** Stateful cutover quiesces the source, acquires a migration fence, snapshots data, translates UID/GID ownership for the target rootless identity, copies into a new physical target volume, verifies checksums, starts the target, and validates health and data before release.

**Invariant:** Source and target cannot write concurrently. Rollback stops and fences the target before the source is reopened. Compose and volume logical identity remain stable in Argus while physical runtime identifiers change explicitly.

### D019: Make audit history tamper-evident

**Decision:** Audit records include actor and session identity, request and correlation IDs, trust domain, target, typed operation, policy version, preview and approval digests, declared and observed revisions, before and after digests, sequence, outcome, and denial/error details.

**Integrity:** Records form an append-only hash chain whose checkpoints are replicated and anchored off-host under retention policy. Evidence bundles carry provenance and signatures. Host-root can still forge future events, but cannot silently rewrite already anchored history.

### D020: Validate public values and artifact contents

**Decision:** Public-schema allowlisting is necessary but not sufficient. Public fields also have value constraints, synthetic-by-default data, length and format checks, and denied-pattern scanning. The artifact uses a file allowlist, forbids source maps and debug metadata, scans final bytes, carries provenance, and has its digest reverified at the public origin.

### D021: Gate four-cell rollout on a disposable pilot

**Decision:** Treat rootless trust-domain viability as conditional until one disposable cell proves subordinate-ID allocation, cgroup delegation, user lingering, storage-driver compatibility, networking and firewall behavior, socket permissions, port strategy, backup access, restart recovery, and sustained resource overhead.

**Reason:** Installed tooling and spare capacity prove feasibility, not production readiness.

### D022: Provision privileged host controls out of band

**Decision:** A root-owned, versioned, idempotent bootstrap bundle run directly by the host administrator creates Unix identities, subordinate IDs, namespaces, firewall policy, cgroup delegation, lingering, and systemd units.

**Boundary:** The bootstrap bundle is not a network service, has no dashboard execution path, accepts configuration rather than arbitrary commands, touches no workload runtime socket, backs up and validates every host change, supports rollback, and emits signed redacted evidence for audit import.

### D023: Restrict mutations during the store rollback window

**Decision:** Until the JSON rollback window closes, reject any mutation that cannot be represented in both schemas. Every permitted journal operation has a versioned reverse transform and passes forward-cutover and rollback parity tests. Entity-model-only mutations begin only after legacy rollback is disabled.

### D024: Give trust domains an explicit kind

**Decision:** Trust domains use `kind: management|legacy|workload`. Management has no realm, zone, workload environment, or runtime socket. Legacy requires `realm: unclassified` and `zone: legacy`. Workload domains require `realm: personal|work` and `zone: sandbox|managed`.

### D025: Keep capability issuance out of central Argus

**Decision:** Central Argus transports requests but holds no capability-signing key. A user-held authenticator signs a challenge bound to domain, request and preview digests, and expiry. A domain-local issuer verifies the assertion against bootstrap-provisioned operator public credentials and issues a one-request domain capability.

**Rotation:** Verification keys use an audited overlap window and revocation reaches every domain before old credentials are rejected. A domain issuer or credential cannot authorize another domain.

### D026: Make legacy writes crash-atomic

**Decision:** Each legacy mutation writes and syncs a `PREPARED` journal record, atomically replaces JSON with transaction ID and revision, then writes and syncs `COMMITTED`. Recovery reconciles prepared, applied, and committed IDs and replays idempotently.

**Verification:** Inject crashes at every write, flush, rename, marker, snapshot, replay, cutover, and rollback boundary.

### D027: Allow one public route, for the nodens website, through a named tunnel

**Status:** Accepted 2026-11-15 by the operator. Partly supersedes the P0 hard rules in `CLAUDE.md` and `docs/PR_WORKFLOW.md` ("no Cloudflare tunnels, no DNS records, no public exposure"), for this route only.

**Decision:** `nodens-production` (a static website with no accounts, forms or secrets) may be published at `nodens.dev`, with `www.nodens.dev` redirecting to it, through a Cloudflare named tunnel. Nothing else becomes public. In detail:

- The route is enforced as an explicit allowlist (workload and hostname) in the exposure config and checked by policy, doctor, reconcile and smoke. Any workload or hostname not on it still fails closed.
- It goes live in two stages: first behind Cloudflare Access limited to the operator (`cloudflare-protected`), and only after that is verified, `cloudflare-public`.
- `nodens-staging`, the dashboard, the control API and every other workload stay tailnet-only.
- Tailscale Funnel, Cloudflare Quick Tunnels, router port forwards and inbound listeners stay banned. The tunnel is outbound-only, and its ingress ends in a 404 catch-all.
- Tunnel credentials stay on the server, outside Git.

**Reason:** The site is meant to be public, and its canonical URL is already `https://nodens.dev`. A named tunnel publishes it without opening inbound ports and keeps origin access behind the existing per-workload ingress. A per-route allowlist keeps the default deny for everything else instead of weakening the gates globally.

**Threat model and rollback:** `docs/NODENS_PUBLIC_ROUTE.md`.

**Verification:**
- `cloudflared tunnel ingress validate`, plus `ingress rule` checks showing that only the allowlisted hostnames match and everything else hits the catch-all.
- A protected-stage probe answers 401/403 without an Access session and 200 with one. A public-stage probe answers 200.
- doctor, reconcile and online smoke are green with the provider enabled.
- Rollback is rehearsed by removing the ingress rule and confirming the hostname stops resolving to the site.

### D028: Keep server-applied access state out of the reviewed access config

**Status:** Accepted 2026-11-16 by the operator (PR-only desired access).

**Decision:** `config/access.json` is reviewed config only. It is the sole home of `desired` and `urls`; its `effective`, `lastAppliedAt` and `lastError` are a reviewed baseline that is never a Cloudflare state. The server writes those three fields only into the ignored `config/access.effective.json`, through the M1 access writer, and every reader sees the baseline merged with that overlay. In detail:

- The writer never writes `access.json` and never writes `desired`. The dashboard, API, CLI, domain agents and `argus-access-apply` may only re-apply the reviewed desired state; any other desired is refused with "desired access changes land through a reviewed pull request". There is no lower-only valve: lowering Cloudflare stays with `argus-cloudflare-rollback`, which lowers only the server effective.
- A Cloudflare effective still needs allowlist, provider and evidence. A missing overlay gives the baseline; a malformed overlay makes every loader exit non-zero.
- Doctor fails on a malformed overlay, a Cloudflare effective in the tracked baseline, unreadable activation evidence, and active protected-stage evidence without a Cloudflare effective (a lost overlay). It warns on overlay entries for untracked workloads.
- `argus-access-reconcile --apply` no longer relabels state; it prints the rollback command.
- The M1 journal checksums cover the overlay; the projection holds the merged view, so `m1 verify` parity is unchanged by the split.
- The overlay and activation evidence are backed up; `argus-m5-runtime-permissions` sets the overlay to the `access.json` contract and evidence to 0644.

**Reason:** The writer rewrote the tracked file on the server, so every activation or rollback left the deploy checkout dirty and a rollback silently rewrote the reviewed desired state. Keeping server state in an ignored overlay ends the dirty checkout, and refusing desired changes keeps Git the only source of desired access.

**Consequences:** The public stage needs a PR that raises desired to `cloudflare-public` first. After a rollback, Git still says the old desired until a follow-up PR lowers it and disables the route. The one-time split of an existing dirty file is `docs/RUNBOOKS/access-effective-split.md`.

**Verification:** `tests/test_argus_access_state.py`, `tests/test_argus_access_effective_migrate.py`, the writer crash-boundary tests in `tests/test_argus_state.py`, and the doctor, reconcile and activation overlay tests in `tests/test_argus_cloudflare_allowlist.py`.

### D029: Run dev builds, tests and previews in personal-sandbox through one helper

**Status:** Accepted 2026-11-21 by the operator, including the shared-daemon residual risk (dev runs share personal-sandbox's rootless daemon with staging). Replaces the local devcontainer model in the old `docs/DEV_ENV_PROTOCOL.md`.

**Decision:** Dev images are built on the Mac and enter personal-sandbox only through `scripts/argus-dev-sandbox`, a root helper reached by `ssh` and exact-word `sudo -n` entries, with every parameter on stdin. In detail:

- `load` accepts one `docker save` archive holding exactly one `argus-dev/<project>:<tag>` image with no identity labels. This is the only image path besides `argus-image-import`, and dev images are never pinned for staging or production.
- `test` and `preview` start containers the helper fully configures: no interface beyond loopback (`--network none` or one shared dev netns), no capabilities, no mounts, no ports, resource limits, and labels `argus.dev=1` plus run, role and slot.
- Firewall discovery skips only containers of exactly that shape, and only in personal-sandbox. Every other container without Compose identity still fails closed.
- Results come back as a capped tar of `/out`. Previews use two fixed tailnet-only routes (`:8460`, `:8461`) to unix sockets through a pinned Caddy sidecar, set up by hand like the staging routes.
- No egress is ever granted for dev runs. Other trust domains, staging data and production are out of scope.

**Reason:** The operator wants nothing but editing on the Mac. Personal-sandbox is already the sealed domain for untrusted code. The helper lets dev runs in without widening the egress policy, handing out the sandbox socket, or opening a public listener.

**Threat model and rollback:** `docs/DEV_SANDBOX_THREAT_MODEL.md`. Residual: dev runs share the rootless daemon with staging, and a separate `personal-dev` cell is the named upgrade.

**Verification:** `tests/test_argus_dev_sandbox.py` (request, archive, label, container-argument and firewall carve-out tests), `tests/test_argus_sudoers.py` with the re-rendered `deploy/sudoers/argus-operator`, and, on `oreochiserver` after the one-time setup, the smoke run in `docs/DEV_ENV_PROTOCOL.md` plus `argus-sandbox-firewall --domain personal-sandbox --verify` with a preview running.

### D030: Run workloads in three splits: sandbox, staging and prod

**Status:** Design agreed 2026-11-24 by the operator; each phase needs its own approval before it changes the server. Narrows D001 and D003 (drops the `work` realm and `work-managed`), replaces D002's role for `legacy-rootful`, and closes the D029 shared-daemon residual.

**Decision:** Workloads run in three roles, each its own rootless cell. Cells keep their current IDs; one registry maps cell to role:

| Role | Cell | Runs |
|---|---|---|
| sandbox | `work-sandbox` (wiped and re-bootstrapped) | `argus-dev` test and preview runs only |
| staging | `personal-sandbox` | `nodens-staging`, `kadath-staging` |
| prod | `personal-managed` | `nodens-production`, `kadath`, `hastur` |

In detail:

- `config/argus/domains.json` is the single list of cells, their role and kind. Every hard-coded domain list reads it, and a test fails on drift. Operator views show role and cell ID together. Unix users, sockets, firewall tables, units and keys keep their names; a rename happens only if a cell is rebuilt for another reason.
- Staging and prod stay separate trust domains under D013. `argus promote` and the privileged lifecycle agent accept only staging to prod; dev images are still never pinned (D029).
- `kadath` and `hastur` move to prod with `stage: production`, since the managed zone has no `none` stage. Each moves on its own through the D018 fenced migration, `kadath` first.
- `legacy-rootful` takes the role `quarantine`, outside the three splits, until the quarantined rootful runtime (#345) is resolved. It keeps its persisted kind `legacy`, and unclassified workloads stay `admission: denied` there.
- The `work` realm and `work-managed` are removed. `stage` stays a per-workload field.
- Network: sandbox gets no network beyond loopback, ever (dependencies are baked into the image; helper containers share the run's namespace), plus the two tailnet-only preview routes. Staging gets no egress and tailnet-only ingress. Prod gets the D027 tunnel and `hastur`'s HTTPS egress, scoped to its bridge by the inner firewall. Nothing else.

**Reason:** The operator wants three clear places for code: where it is developed, where it is tried, and where it lives. Dev runs stop sharing a daemon with staging, and live data stops sharing one with unreleased staging code. Reusing the empty, already-provisioned cell and keeping cell IDs avoids re-provisioning identities on the live server for no security gain. No work workloads remain, so the personal/work boundary costs code without protecting anything; bringing work back needs a new decision.

**Threat model, phases and rollback:** `docs/TRUST_SPLITS.md`.

**Verification:** per phase, as listed in `docs/TRUST_SPLITS.md`, including the pairwise trust-domain matrix under "Required Adversarial Verification" after every phase that changes a cell.

### D031: Keep cold data on an encrypted second disk at /srv/storage

**Status:** Accepted 2026-12-05 by the operator. Tracking: [#483](https://github.com/pxm-0/argus/issues/483). The disk was prepared by hand before the issue existed; #483 records that deviation from the `server-required` rule above.

**Decision:** A second internal disk, LUKS2 with ext4 inside, mounted at `/srv/storage`, holds large, rarely read data, first the nightly workload file backups. In detail:

- Boot never depends on it: crypttab and fstab both use `nofail` with a 60 s device timeout, the filesystem remounts read-only on errors, and the bare mountpoint is immutable so nothing lands on the root disk while it is absent.
- Anything moved there keeps its old path through a bind mount that is `WantedBy=local-fs.target` (never `RequiredBy`), rehearsed with the disk absent on `oreochiserver-sim` first.
- Live cell storage (`/var/lib/argus`, rootless data roots, databases, container layers) stays on the root disk.
- The disk unlocks from a root-only key file on the root disk. An operator passphrase in a second keyslot is the recovery path if the root disk dies; header backups are kept on and off the host.
- `config/argus/host-storage.json` lists the mounts to guard. `argus-alert` pages when one is missing or read-only and warns and pages at 80 % and 90 % usage; a root timer (`argus-storage-health`) summarizes SMART for it.

- Residual: `argus-storage-health` runs as root from the `/srv/argus` checkout, which `oreo` can write, like the other root units listed in `docs/RUNBOOKS/root-owned-release.md`. It joins that migration; it writes only into a root-owned `runtime/storage/` with an exclusive temp file.

**Reason:** The root disk was at 73 % with backups, staging snapshots and caches. A failed mount must be loud because `nofail` makes it otherwise silent: a oneshot whose mount dependency fails ends inactive, not failed, so neither `unit-failed` nor backup staleness fires. Encryption is the only protection that still works for a disk that dies and cannot be wiped.

**Runbook and rollback:** `docs/RUNBOOKS/host-storage-disk.md`.

**Verification:** `tests/test_argus_alert.py` (`StorageTest`) and `tests/test_argus_storage_health.py`; on `oreochiserver`, the remount-read-only and stopped-mount checks in the runbook open and resolve `storage-mount:/srv/storage`.

### D032: Allow a second public route, for the Concordance archive, through the D027 tunnel

**Status:** Accepted 2026-12-07 by the operator. Tracking: [#489](https://github.com/pxm-0/argus/issues/489). Partly supersedes the P0 hard rules in `CLAUDE.md` and `docs/PR_WORKFLOW.md` and widens D027, for this route only. Accepting it enables nothing: each rollout stage still lands through its own PR.

**Decision:** `concordance-archive` (a read-only web server for published, prebuilt Concordance releases, with no accounts, forms or secrets) may be published at `concordance.nodens.dev` through the existing D027 named tunnel. Nothing else becomes public. In detail:

- The D027 allowlist gains exactly one entry (workload `concordance-archive`, hostname `concordance.nodens.dev`). Any other workload or hostname still fails closed.
- `concordance-editor` (control plane, publisher, render runner, database, object storage) stays tailnet-only and keeps `public` in its forbidden targets.
- The archive has no network path to the editor; the only coupling is the read-only release tree the publisher writes and switches atomically.
- It goes live in the D027 stages: `cloudflare-protected` first, then `cloudflare-public` after a reviewed PR raises desired access (D028).
- Tailscale Funnel, Quick Tunnels, router port forwards and inbound listeners stay banned; the tunnel stays outbound-only with its 404 catch-all.
- Images, Compose templates, manifest operations, editor secrets and a tailnet deploy are prerequisites in their own PRs, not part of this decision.

**Reason:** Concordance is a publication archive meant to be read publicly, and its production config already names `https://concordance.nodens.dev`. Its public half is static at request time, like `nodens-production`, so the D027 mechanism fits. The new risk is that a private workload produces the public content; the controls make that a one-way, reviewed release boundary.

**Threat model and rollback:** `docs/CONCORDANCE_PUBLIC_ROUTE.md`.

**Verification:**
- `cloudflared tunnel ingress validate`, plus `ingress rule` checks showing only the allowlisted hostnames match and everything else hits the catch-all.
- Allowed and denied branch tests for the new allowlist entry in policy, doctor, reconcile and smoke.
- Public-hostname probes answer 404 for the editor route prefixes, and a release inventory check finds only expected public files.
- Protected-stage probe 401/403 without Access and 200 with it; public-stage probe 200.
- Rollback rehearsed by removing the ingress rule and confirming the hostname stops serving the archive while `nodens.dev` keeps serving.

### D033: Allow HTTPS egress for the Concordance editor's login client, on its own bridge

**Status:** Accepted 2026-12-08 by the operator. Tracking: [#497](https://github.com/pxm-0/argus/issues/497). Amends D030's prod network line for this one bridge only. Accepting it enables nothing: the firewall change and the editor deploy each land in their own PR.

**Decision:** In prod (`personal-managed`), the `concordance-editor` control plane may reach DNS and HTTPS on the internet, so it can sign users in through the Yog-Sothoth identity authority. Nothing else in the editor gets egress. In detail:

- Egress is bound to a dedicated second bridge that only the control plane joins (Concordance's `identity-egress` network). The database, object storage, publisher, render runner and mail catcher stay on the editor's sealed bridge, which has no uplink.
- The allowance is DNS to the cell's resolver plus TCP 443, the same shape as `hastur`'s. No other port or protocol.
- Typed-deploy workloads gain an optional egress declaration in reviewed config (workload, bridge, allowance, reason). Rules are rendered only from that declaration, never by hand. The firewall refuses a declaration in a staging or sandbox cell, on a workload's main bridge, or for any workload this decision does not name.
- Staging gets none: `concordance-editor-staging` runs standalone login (local accounts) with no egress, as D030 requires.
- The rule lands ahead of its use. The authority is not live yet, so prod also starts in standalone login. Switching to federated login once the authority is deployed and its issuer verified is an editor configuration change, not a new decision. Egress for any other service, port or workload needs a new decision.
- The render runner stays sealed: renders use the TeX package cache baked into the image, and a document that needs an uncached package fails instead of downloading.

**Reason:** Federated login is the editor's only outbound need, and Concordance's production Compose file already isolates the identity client on its own network, so the hole can be as narrow as one container on one bridge. The operator chose to land the mechanism before the authority exists, so editor onboarding is not blocked on a firewall change later.

**Threat model and rollback:** `docs/CONCORDANCE_EDITOR_EGRESS.md`.

**Verification:**
- Firewall render tests for the allowed branch (prod cell, dedicated bridge, declared workload) and each denied branch (staging or sandbox cell, main bridge, undeclared workload, extra port).
- On `oreochiserver`, the `personal-managed` firewall plan differs from the installed policy only by the new bridge's own-traffic rule, its DNS and TCP 443 rules and its masquerade line.
- Connectivity probes after the editor deploy: the control plane reaches an HTTPS host; the database, object storage, publisher and runner reach nothing outside their bridge; the control plane cannot reach a non-443 port.
- Rollback rehearsed: removing the declaration and re-applying the plan drops the rules, and the editor keeps working in standalone login.

### D034: Show the dashboard, read-only, at argus.nodens.dev behind Cloudflare Access

**Status:** Accepted 2026-12-11 by the operator; superseded by D035 on 2026-12-13. Tracking: [#523](https://github.com/pxm-0/argus/issues/523), [#524](https://github.com/pxm-0/argus/issues/524), [#525](https://github.com/pxm-0/argus/issues/525), [#526](https://github.com/pxm-0/argus/issues/526). Accepting it enables nothing: each rollout step lands through its own PR. It partly supersedes the P0 hard rules in `CLAUDE.md` and `docs/PR_WORKFLOW.md` and amends D027's "the dashboard and control API stay tailnet-only", for this read-only route only.

**Decision:** The operator may view the Argus dashboard at `argus.nodens.dev` through the existing D027 named tunnel. It is never public and it cannot operate anything. In detail:

- Cloudflare Access, limited to the operator, sits in front of the hostname.
- The origin does not rely on Access alone. It verifies the Access token (signature, audience, issuer, expiry and operator identity) on every request, static files included, and refuses when it cannot.
- The route has its own proxy listener on a unix socket. It accepts only `GET` and `HEAD`, forwards no cookies, tailnet identity or `X-Argus-*` headers from the client, and never adds the proxy credential, so no operator session can exist on it.
- No Argus credential (control token, TOTP code, session cookie) crosses Cloudflare.
- The hostname is declared as an operator route in the exposure config, apart from `publicAllowlist`, so no workflow can promote it to `cloudflare-public`.
- Operating Argus through this hostname needs a new decision.
- Tailscale stays the operator's control path. Funnel, Quick Tunnels, router port forwards and inbound listeners stay banned.

**Reason:** The operator wants to check the estate from a device that is not on the tailnet. Viewing covers that. Control would send credentials through a third party that terminates TLS and would put restart, rollback and access operations one account compromise closer to the internet.

**Threat model, plan and rollback:** `docs/ARGUS_OPERATOR_ROUTE.md`.

**Verification:**
- Tests for each refused token case (missing, bad signature, wrong audience or issuer, expired, unknown identity, signing keys unavailable) and for the one allowed case.
- On `oreochiserver`, a request sent straight to the route's socket without a valid token is refused, and every method other than `GET` and `HEAD` is refused with one.
- An unauthenticated probe of the hostname is blocked by Access; the operator confirms the dashboard loads through it.
- Rollback rehearsed by removing the ingress rule and restarting the connector, after which `nodens.dev` serves again.

### D035: Replace the D034 operator view with a public, sanitized status page at argus.nodens.dev

**Status:** Accepted 2026-12-13 by the operator. Tracking: [#543](https://github.com/pxm-0/argus/issues/543), [#544](https://github.com/pxm-0/argus/issues/544), [#545](https://github.com/pxm-0/argus/issues/545). Accepting it enables nothing: the build and the rollout each land through their own PR. It supersedes D034, partly supersedes the P0 hard rules in `CLAUDE.md` and `docs/PR_WORKFLOW.md`, and amends D027's "the dashboard and control API stay tailnet-only" for this one page.

**Decision:** `argus.nodens.dev` serves a public status page that anyone can open without signing in. It shows only facts chosen field by field, and it cannot operate anything. In detail:

- The route keeps D034's listener socket, ingress rule and exposure declaration (`operatorRoute`), so nothing new is reachable from the connector. It stays out of `publicAllowlist`: no workload can be promoted through it.
- The listener serves one static directory that holds only the status page, and one API path, `/api/public-status`. It accepts only `GET` and `HEAD` and drops cookies, tailnet identity and `X-Argus-*` headers. The full dashboard, its state, metrics files and every other API path answer 404 on it.
- `/api/public-status` builds a new document from named fields. Nothing is passed through from the dashboard state. It may hold only:
  - workloads named in a reviewed public list (`config/argus/public-status.json`), each under the label that list gives it;
  - for each of those, health (healthy, failing, stale, unknown) with the time of the last check, and whether its running image matches its pin;
  - how many workloads are not listed, without names;
  - the number of open alerts, without details;
  - host uptime, load, and CPU, memory and root-disk use as percentages.
- It never holds addresses, ports, URLs, routes, hostnames other than its own, trust domains, image digests, paths, backup settings, audit events, actor identities, alert text or error messages. A test fails the build if any other field appears.
- Cloudflare Access is removed from the hostname once the page is live. Anything that needs a login stays on the tailnet.
- Operating Argus through this hostname, or showing anything beyond the list above, needs a new decision.
- Tailscale stays the operator's control path. Funnel, Quick Tunnels, router port forwards and inbound listeners stay banned.

**Reason:** The operator wants to check the estate at a glance from any device without signing in. D034's view needed an Access login and showed details that would help an attacker plan. A short, allowlisted summary covers monitoring and leaves nothing worth protecting behind a login.

**Threat model, plan and rollback:** `docs/ARGUS_PUBLIC_STATUS.md`.

**Verification:**
- Tests that `/api/public-status` emits only the allowlisted fields, leaves out unlisted workloads, and never contains digests, addresses, paths or identities taken from a sample of the real dashboard state.
- A listener test that the public socket serves only the status directory and `/api/public-status`, and refuses other methods.
- On `oreochiserver`, before Access is removed: requests sent straight to the socket return the page and the status document, and 404 for `/api/dashboard-state`, `/api/metrics`, `/metrics.json`, `/app.js` and `/index.html` of the dashboard.
- After Access is removed: an unauthenticated probe of the hostname returns the page, and the same 404 paths hold through Cloudflare.
- Rollback rehearsed: disabling the operator route cuts the hostname to the 404 catch-all while `nodens.dev` keeps serving.

### D036: Serve the Argus control panel at arguscontrol.nodens.dev behind Cloudflare Access and Argus sign-in

**Status:** Accepted 2026-12-15 by the operator. Accepting it enables nothing: the build and the rollout each land through their own PR. It amends D027's and D035's "the dashboard, the control API's operations and sign-in stay tailnet-only" for this one hostname. D035's public status page is unchanged.

**Decision:** `arguscontrol.nodens.dev` serves the full Argus dashboard and control API, the same as the tailnet dashboard, behind two independent checks. In detail:

- Cloudflare Access guards the hostname: one-time PIN to the operator's email address, no other identity on the allow rule.
- The origin verifies the Access token on every request (signature, issuer, audience, expiry) and takes the operator identity only from it. Issuer, audience and key URL come from server configuration. The D034 verifier is restored for this.
- The Argus sign-in (bootstrap token plus TOTP), sessions, CSRF tokens, lockout and operation policy apply unchanged. A passed Access login alone unlocks nothing.
- The route has its own listener socket and its own exposure declaration (`controlRoute`), out of `publicAllowlist`. The listener deletes client `X-Argus-*`, `Tailscale-*` and identity headers and adds the proxy credential itself.
- The API's allowed origins become the tailnet URL and `https://arguscontrol.nodens.dev`, nothing else.
- It offers no operation the tailnet dashboard does not. Adding one, another hostname, or dropping either check needs a new decision.
- Tailscale stays a control path. Funnel, Quick Tunnels, router port forwards and inbound listeners stay banned.

**Reason:** The operator wants to operate Argus from devices that are not on the tailnet. Access keeps strangers off the origin entirely; the Argus sign-in keeps a stolen email or Cloudflare account from being enough.

**Threat model, plan and rollback:** `docs/ARGUS_CONTROL_ROUTE.md`.

**Verification:**
- Verifier tests: bad signature, wrong audience or issuer, expired token, unknown or disabled operator, and missing config all refuse.
- A listener test that the control socket strips client identity headers and sets identity only from the verified Access result.
- An origin test that only the two allowed origins pass.
- On `oreochiserver`, before the route is enabled: requests straight to the socket without a valid Access token get no identity and cannot sign in or operate.
- After enabling: an unauthenticated probe of the hostname gets the Access login, not the dashboard.
- Rollback rehearsed: disabling the control route cuts the hostname to the 404 catch-all while `nodens.dev` and `argus.nodens.dev` keep serving.

## Viability Evidence

Evidence was collected read-only from the primary host on 2026-07-14. Detailed output remains in the private task transcript and must be recollected under the server-required issue before it is used as acceptance evidence.

### Host capability

- The Linux host had sufficient observed CPU, memory, and storage headroom for a disposable pilot at observation time.
- The current Docker runtime is rootful and uses standard Linux container security options.
- Rootless Docker setup tooling is installed.
- Hardware-backed VM isolation was not available to the observed host configuration.
- OS-container tooling exists but no corresponding service was observed active.

**Conclusion:** The first rootless trust-domain pilot passed D021 on 2026-07-21. The personal-sandbox cell proved subordinate-ID allocation, cgroup v2 delegation through a lingering user manager, rootless overlay storage, a no-port RootlessKit namespace with a boot-restored default-drop firewall, private socket ownership, daemon restart recovery, and host reboot recovery. This accepts the pilot architecture; it does not authorize automatic rollout to additional trust domains or workloads without their own reviewed classification, capacity, migration, and rollback evidence.

### Current containment gaps

- Multiple services have broader host reachability than the target policy allows.
- Existing resources violate target containment controls and require remediation.
- Current containers share a rootful runtime and operator-owned host tree.
- Legacy resource and registry/runtime identity drift exists.
- Tailscale protects intended operator ingress but does not by itself isolate containers, mounts, credentials, data stores, or local-network listeners.

**Conclusion:** The host is viable for Argus, but existing resources must remain quarantined until [#131](https://github.com/pxm-0/argus/issues/131) closes the containment and evidence gaps.

### Evidence gap

The unprivileged session could observe reachability indicators but could not verify privileged firewall policy. Firewall behavior therefore remains unknown rather than assumed safe.

**Required resolution:** Capture privileged firewall and Docker-forwarding evidence under [#131](https://github.com/pxm-0/argus/issues/131) before declaring the containment baseline complete.

## Read-only Commands Used

The following command classes informed the architecture. Outputs were reviewed locally and only sanitized conclusions are retained here.

```text
repository and GitHub state inspection
selected container/runtime inventory commands
managed and legacy root metadata checks
private-ingress status inspection
host capacity and virtualization capability checks
listener and unprivileged firewall-policy inspection
```

## Delivery Ledger

Status snapshot: 2026-07-14. Follow the linked GitHub items for current state.

| Item | Tracking | State |
|---|---|---|
| Trust-domain and portfolio architecture | [#130](https://github.com/pxm-0/argus/issues/130) | In progress in [PR #136](https://github.com/pxm-0/argus/pull/136) |
| Legacy quarantine and containment baseline | [#131](https://github.com/pxm-0/argus/issues/131) | Planned; server required |
| Trust-domain model, policy, and evidence | [#132](https://github.com/pxm-0/argus/issues/132) | Planned |
| Isolated runtime cells and scoped agents | [#133](https://github.com/pxm-0/argus/issues/133) | Planned; server required |
| Portfolio export, mirror, and public origin | [#134](https://github.com/pxm-0/argus/issues/134) | Planned |
| Workload classification and migration | [#135](https://github.com/pxm-0/argus/issues/135) | Planned; server required |

## Change Protocol

New architecture decisions append a numbered entry. A reversal must name the superseded decision, explain why the evidence changed, and link the PR or issue authorizing the change. Runtime observations are timestamped and never silently promoted from observed to declared state.

## Required Adversarial Verification

Containment evidence must include a pairwise trust-domain matrix. From every source domain, tests attempt access to every other domain's runtime socket, storage root, host, LAN, private-overlay, legacy-runtime and cross-domain network destinations, volumes, credentials, routes, and scoped operation agent. Every undeclared path must fail, including after daemon restart and host reboot.

Portfolio fixtures must deliberately include nested denied fields, secret markers, internal addresses, source maps, embedded metadata, live API references, mutation code, and unexpected schema fields. The mirror must block publication when a fixture survives export, the artifact digest changes after validation, or the public origin can reach the operator estate.
