# M5 Retained Workload Cutover

This phase moves the five retained Compose projects from the legacy rootful
daemon into the sealed rootless sandboxes. It consumes a new final stage
created after each workload's declared writers are stopped.

## Fixed placement

| Workload | Sandbox | Compose project | Private endpoint |
| --- | --- | --- | --- |
| Hastur | `personal-sandbox` | `hastur` | tailnet HTTPS `8445` |
| Kadath | `personal-sandbox` | `kadath-live` | tailnet HTTPS `8443` |
| Nodens | `personal-sandbox` | `nodens` | tailnet HTTPS `8444` |

LociGraph was retired before this retained-workload cutover. See
[`RETIRED_LOCIGRAPH.md`](RETIRED_LOCIGRAPH.md) for the destruction evidence.
Intake OS was retired after cutover and `work-sandbox` now holds no workload;
see [`RETIRED_INTAKE_OS.md`](RETIRED_INTAKE_OS.md).

The target Compose network remains `internal: true`. A Caddy sidecar on that
network listens on a sandbox-owned Unix socket. Tailscale Serve connects
directly to the socket. The cutover does not publish a Docker port, start
Funnel or Cloudflare, create DNS, or alter router rules.

The sandbox firewall permits forwarding only between Docker bridge
interfaces inside the same trust domain. Input, output, cross-domain, and
slirp/tap egress remain default-deny.

## Fenced flow

For one workload:

1. Confirm every source container is running and healthy, the target Compose
   project is empty, the immutable ingress image is present, and staging has
   enough capacity.
2. Capture the live containers' runtime environment in memory. Values are
   never printed, backed up, or committed. Root constructs the runtime files
   atomically below a no-follow, root-owned anchor. Files remain root-owned,
   mode `0640`, and are only group-readable by the sandbox identity.
3. Stop the workload's declared writers.
4. Run a final logical/content restore drill while those writers remain
   stopped.
5. Stop the remaining source services.
6. Verify the root-only stage checksums and target-Compose digest, rerun the
   staging security validator, then write the root-owned target runtime
   Compose file with mode `0640`, group-readable by the sandbox identity.
7. Start the target with the original Compose project name and no published
   ports.
8. Require every target container to be running, every configured healthcheck
   to pass, and the Unix-socket HTTP probe to succeed.
9. Switch only that workload's Tailscale Serve port to the Unix socket and
   verify the tailnet HTTPS endpoint.

The root-owned runtime leaf uses a deterministic short digest of the stage ID
so every host-side ingress socket stays below Linux's Unix-socket pathname
limit. The full stage ID remains in cutover evidence.

The final stage also proves that each workload image can be unpacked by the
rootless daemon. If an OCI layer is incompatible with the daemon's UID map,
staging creates a stopped container from the immutable source image, exports
that pristine image filesystem, imports it into the target, reconstructs
supported operational image configuration through Compose, and proves the
imported image can unpack. It never exports the live workload container.
Environment comes from the separately captured live container configuration
and never appears in import arguments. The root-only rootfs artifact,
source/target image mapping, and checksums are recorded in stage evidence.
Images that declare volumes or unsupported runtime metadata are refused rather
than flattened.

A root-only phase journal is fsynced before every mutation. Source restart
policies are fenced to `no` before writers stop, so a reboot cannot
automatically start the legacy writers beside a target.
If pre-authority recovery is needed, the existing stopped source containers
are restarted directly—already-healthy dependencies are preserved and stopped
dependencies precede writers—so captured configuration is preserved and
Compose interpolation cannot replace credentials with blanks.

Target containers also use restart policy `no`. Each accepted cutover enables
a root-owned, retrying systemd timer that reconciles only the authoritative
target. Reconciliation waits for the rootless Docker socket, verifies the
source fence, prepares the private socket directory, starts the preserved
Compose project, re-locks the socket directory, and rechecks the tailnet
endpoint. A source that was explicitly retired may be absent: the accepted
evidence must still record `sourceStopped=true`, a positive source container
count, and zero resurrection schedules. The periodic retry also handles a
sandbox-daemon-only restart. This prevents daemon-restart races from starting
both source and target writers.

Historical accepted records created before the resurrection-schedule field are
upgraded only while the source project is still inspectable and the live
schedule sweep is empty. Reconcile writes a root-only copy of the prior record
before binding that zero-schedule observation; an already absent source with
missing evidence remains refused.

For stateful workloads, authority is durably committed immediately before
the target starts. Failures before that boundary restore the previous
firewall and restart policies and may restart the source only after target
absence is proven. Failures after that boundary keep the source stopped and
require manual target-authority recovery; stale source data is never started
automatically. Nodens is stateless and retains the explicit rollback
operation.

## Sealed credentials

Staging excludes workload credential directories, so any credential a sandboxed
workload needs is delivered from `/etc/argus/workload-credentials/<workload>/`
as a read-only bind rendered by cutover. Never a `/home/oreo` bind.

Provision before preflight (hastur example, `personal-sandbox`):

```bash
sudo install -d -o root -g argus-personal-sandbox -m 0750 \
  /etc/argus/workload-credentials/hastur
sudo install -o root -g argus-personal-sandbox -m 0640 \
  /path/to/credential.json \
  /etc/argus/workload-credentials/hastur/credential.json
```

Preflight and apply refuse to continue unless the directory is root-owned
`0750`, grouped to the sandbox identity, and contains only root-owned `0640`
regular files. The mount target and any workload-specific runtime environment
(hastur: its in-process schedule settings)
live in that workload's cutover spec.

## Declared egress

Egress is a declared protocol, not an ad-hoc firewall edit. Every workload spec
must carry an `egress` key; `None` means sealed on purpose and renders no rules.

```python
"egress": {
    "resolver": "10.0.2.3",
    "allow": (("tcp", 443),),
    "reason": "scheduled job egress",
}
```

Rules are derived from the declaration only: a forward allowance scoped to that
workload's bridge, the matching return path, a resolver allowance on 53, and a
nat masquerade for that bridge. A workload without a declaration cannot acquire
a hole, and the bridge is pinned to `argus-<workload>` so a rule names one
interface instead of Docker's non-deterministic `br-<id>`.

RootlessKit translates container connections into host connections owned by the
sandbox identity. The host guard therefore needs a second, coarser allowance for
the `argus-personal-sandbox` UID on TCP/443. `argus_host_guard.py` renders that
allowance before the UID's default drop; the inner firewall remains the gate that
restricts it to Hastur's pinned bridge. The `work-sandbox` host guard receives no
allowance and stays fully sealed. Applying the sandbox bootstrap backs up the
installed guard before replacing it and validates that workload and volume
inventory did not change.

On an accepted sandbox, update that outer guard through the host-only path:

```bash
sudo ./scripts/argus-m5-sandbox-bootstrap \
  --domain personal-sandbox \
  --apply-host-guard \
  --acknowledge-host-egress
```

This path backs up and validates the guard, proves the inner policy and workload
inventory did not change, and does not restart the sandbox daemon. A full
bootstrap refuses to overwrite a workload-managed inner policy; changing the
inner policy still requires the separately acknowledged `--apply-egress` flow.

The nft table is per trust domain, so applying policy installs every
declaration in that domain:

```bash
sudo ./scripts/argus-m5-workload-cutover \
  --workload hastur \
  --apply-egress \
  --acknowledge-m5-egress-policy
```

Reconcile reports `egressPolicyDrift` but never installs policy on a timer.
Converging automatically is a deliberate later step, not a side effect.

Verify after any policy change or cutover:

```bash
sudo ./scripts/argus-m5-egress-verify --domain personal-sandbox
```

Each workload is probed in both directions: declared destinations must be
reachable, undeclared destinations must fail closed, and a hung probe counts as
a failure rather than a pass. Exit status is non-zero when any expectation or
the drift check fails.

## Refreshing an accepted target

A stateful cutover is one-way. `--apply` refuses while the target is present
and the source is fenced, `--rollback` is gated for stateful workloads, and
`--reconcile` deliberately reuses the accepted Compose byte for byte. So a
declaration added to a spec *after* acceptance cannot reach the running
workload.

An accepted workload image may be replaced only when its service, immutable
image ID, source repository, revision, and offline syntax checks are declared in
the workload spec. `--refresh` verifies the target daemon has that exact image,
checks its OCI provenance labels, verifies the declared source-file digests, and
runs every syntax check with `--network none` before stopping the accepted container. The previous Compose is
retained for automatic recovery, and named volumes are never removed.
The steps for a new Hastur version are in
[`RUNBOOKS/hastur-release.md`](RUNBOOKS/hastur-release.md).

For Hastur, revision `82e5f437e6858763b37f561bf9094e41920fab05`
includes the in-process scheduler and a run-history index. Without that index,
a growing history query spills its sort to temporary storage; this rootless overlay rejects the spill with `EOVERFLOW`,
which Node reports as SQLite error 14. Both the workload replacement and its
Caddy 2.11.4 ingress sidecar are flat-rootfs images because their accepted
layered images cannot be instantiated again by the current rootless storage
driver. Refresh proves both pinned images can unpack before stopping the
accepted project. SSH export remains retired in the sandbox: no private key is
delivered, and `AUTO_EXPORT_ON_STORAGE_THRESHOLD=false` prevents a scheduled
run from triggering a knowingly unusable export path.

Hastur hit all three at once: sealed credentials, the schedule
overlay, and a declared egress policy each landed after it was cut over, so
the running project had no `/app/auth` mount, no schedule variables, and a
non-deterministic `br-<id>` bridge that no declared rule could name.

`--refresh` rewrites the accepted Compose in place and recreates the project:

```bash
sudo ./scripts/argus-m5-workload-cutover \
  --workload hastur \
  --refresh \
  --acknowledge-m5-workload-refresh
```

It requires accepted cutover evidence and a still-fenced source, and it
validates credentials before touching anything. The runtime directory, ingress
binds, socket path, and Serve mapping are unchanged, so only container and
network identity move — which is what renames the bridge. `down` never
receives `-v`, so named volumes carrying workload state survive; for hastur
that is `argus_stage_hastur__app_data` mounted at `/app/data`.

The previous Compose is kept beside it as `docker-compose.json.before`. If any
verification fails, that file is restored and the known-good project is brought
back up. The source stays fenced either way: stale data is never started
automatically.

Refreshing with no spec drift is a no-op and reports `"refreshed": false`
rather than bouncing a healthy workload. Each accepted refresh increments
`refreshGeneration` in the cutover evidence.

## Commands

```bash
sudo ./scripts/argus-m5-workload-cutover --workload nodens --preflight
sudo ./scripts/argus-m5-workload-cutover \
  --workload nodens \
  --apply \
  --acknowledge-m5-workload-cutover
```

Stateless rollback:

```bash
sudo ./scripts/argus-m5-workload-cutover \
  --workload nodens \
  --rollback \
  --acknowledge-m5-workload-cutover-rollback
```

Run workloads sequentially. The global lock refuses overlapping cutovers.
Do not delete the stopped source containers or final stage artifacts until
the final acceptance checkpoint is approved.

## Nodens staging (sandbox) and production (managed)

Operator decision (#322, BRIDGE §7.2): `personal-sandbox` is the staging
environment and `personal-managed` the production environment for every
Nodens project. `nodens-staging` runs in `personal-sandbox` (realm `personal`,
zone `sandbox`, stage `staging`); `nodens-production` runs in
`personal-managed` (zone `managed`, stage `production`). Each has its own
trust domain, Compose project, network, ingress socket, and tailnet route
(BRIDGE §7.7). Both run the same image ID; production never receives a
rebuilt artifact (BRIDGE §7.6).

`nodens-staging` is a typed-deploy, image-pinned workload: it is not
`sandboxReconcileOnly`, has no `argus-m5-workload-*` reconcile timer, and is
never built from source. The legacy sandbox `nodens` workload (`:8444`) is
separate and is retired on its own after staging is verified.

The reviewed runtime is the tracked `workloads/<id>/source/compose.yml`
(`security.trackedByArgusGit: true`); the rest of `source/` stays ignored.
Neither domain publishes ports and both deny default egress, and deploys use
`--pull never`, so images reach a domain only through `argus-image-import`.
The two Compose files may differ only in workload name, image pin,
ingress path, and pinned bridge name.

### Typed-deploy projects in the sandbox firewall

The domain firewall (`argus-sandbox-firewall`, cutover `--apply-egress` and
re-runs, `argus-m5-egress-verify`, reconcile `egressPolicyDrift`) counts two
kinds of project (#354):

- **Cutover projects**: `lifecycle: active` with
  `migration.targetTrustDomain` equal to the domain. Each must be running.
  Rules, egress, connectivity, and the probe matrix are unchanged for them.
- **Typed-deploy projects**: classification `trustDomain` equal to the
  domain, `actions.sandboxReconcileOnly` not true, and manifest
  `operations.deploy.allowed: true`. The manifest must declare
  `runtime.compose.bridge` (`argus-` prefix, at most 15 characters), and the
  Compose network must pin the same name in
  `driver_opts.com.docker.network.bridge.name`. A typed project with no bridge
  declaration refuses the whole domain.

A typed project is optional at runtime. Its bridge always renders exactly one
own-traffic rule, for example
`iifname "argus-ndns-stg" oifname "argus-ndns-stg" accept;`, so the persisted
policy does not change when staging is stopped or deployed. It gets no
egress (an egress declaration naming it is refused), no cross-project
connectivity (a policy naming it is refused), and it is not in the probe
matrix. Discovery still refuses any project that is neither kind, any typed
project on a bridge other than its declared one, and any missing cutover
project.

| Workload | Bridge |
| --- | --- |
| `nodens-staging` | `argus-ndns-stg` |
| `nodens-production` | `argus-ndns-prd` (not yet deploy-enabled) |
| `kadath-staging` | `argus-kdth-stg` |
| `career-ops-staging` | `argus-crop-stg` |
| `career-ops-production` | `argus-crop-prd` |

After this lands, regenerate and apply the `personal-sandbox` policy once (the
only change is the `argus-ndns-stg` rule); until then reconciles report
`egressPolicyDrift: true`.

| Workload | Trust domain | Compose project | Ingress socket | Tailnet route |
| --- | --- | --- | --- | --- |
| `nodens-staging` | `personal-sandbox` | `nodens-staging` | `/var/lib/argus/sandbox-ingress/nodens-staging/upstream.sock` | `:8450` |
| `nodens-production` | `personal-managed` | `nodens-production` | `/var/lib/argus/managed-ingress/nodens-production/upstream.sock` | `:8451` |

Routes are tailnet-only. Never Funnel, Cloudflare, or a public listener.

### One-time host setup

`route_contract` accepts only loopback HTTP targets, so Argus cannot apply a
Serve mapping to a Unix socket. Create each ingress directory, owned by its
domain's identity, and the Serve mappings by hand, once:

```bash
sudo install -d -m 0711 -o root -g root /var/lib/argus/sandbox-ingress
sudo install -d -m 0700 -o argus-personal-sandbox -g argus-personal-sandbox \
  /var/lib/argus/sandbox-ingress/nodens-staging
sudo install -d -m 0711 -o root -g root /var/lib/argus/managed-ingress
sudo install -d -m 0700 -o argus-personal-managed -g argus-personal-managed \
  /var/lib/argus/managed-ingress/nodens-production
for domain in personal-sandbox personal-managed; do
  sudo ./scripts/argus-image-import --domain "$domain" \
    --image docker.io/library/caddy@sha256:<caddy-digest>
done
sudo tailscale serve --bg --https=8450 \
  unix:/var/lib/argus/sandbox-ingress/nodens-staging/upstream.sock
sudo tailscale serve --bg --https=8451 \
  unix:/var/lib/argus/managed-ingress/nodens-production/upstream.sock
tailscale serve status   # 8450 and 8451, tailnet only
tailscale funnel status  # must be empty
```

Pin the Caddy ID the import prints as the `argus-ingress` image in both
Compose files; it must be the same ID in both domains.

Onboarding changes only tracked config. Once, after an onboarding PR is
pulled on the server, register new workloads in private M1 (insert-only,
audited, checkpointed; see `docs/ARGUS_M1_AUDIT_ANCHOR.md`) before any
retirement reconcile:

```bash
sudo argus m1 sync
sudo argus m1 sync --apply --confirm sha256:<plan-digest>
```

M1 entity and projection rows derive from the legacy classification, privacy,
and access registries, not from `workload-classification.json`, so moving a
workload between trust domains leaves M1 converged.
`sudo argus m1 sync` must report no changes (every count `0`).

### Release flow

The CLI automates steps 1, 2, 6 and 7: `argus release pin nodens-staging
--image ghcr.io/pxm-0/nodens@sha256:<D>` imports the digest into the sandbox
domain, rewrites only the `image:` line, runs `argus check`, and opens the pin
PR (`--dry-run` prints the diff). `argus promote nodens-staging
nodens-production` imports the same digest into the production domain, requires
the same image ID, checks that a staging deploy of that ID succeeded and that
the two Compose files differ only in workload name, compose project, bridge,
ingress path and secret refs, then opens the promotion PR. Neither deploys;
steps 3, 4, 5, 8 and 9 stay manual. The numbered steps below are the manual
equivalent.

1. **Import into staging.** After nodens CI publishes
   `ghcr.io/pxm-0/nodens@sha256:<D>`:
   `sudo ./scripts/argus-image-import --domain personal-sandbox --image ghcr.io/pxm-0/nodens@sha256:<D>`.
   It prints `imageId`, the ID the domain reports. Pin that ID, never `<D>`:
   they can differ. Test that a container can be created from it, to catch a
   rootless EOVERFLOW unpack failure:
   `sudo runuser -u argus-personal-sandbox -- docker --host unix:///var/lib/argus/personal-sandbox/docker.sock create --name argus-import-probe sha256:<ID>`,
   then `... rm argus-import-probe`.
2. **Pin PR.** Set `image: sha256:<ID>` for `nodens` in
   `workloads/nodens-staging/source/compose.yml`. Merge it.
3. **Pull on the server.** `git -C /srv/argus pull --ff-only`. Never edit
   `/srv/argus` by hand.
4. **Deploy staging.** The dashboard has no `workload.deploy` button; use the
   session API from the signed-in dashboard tab's browser console, where
   `app.js` defines `apiPost` (adds the CSRF header and `Idempotency-Key`) and
   `ensureStepUp` (approval needs a step-up session; enter the bootstrap
   credential in the operator field first). Create the preview only after the
   pull, or it is `revision-stale`:

   ```js
   const w = "nodens-staging", operationType = "workload.deploy";
   const parameters = { targetRevision: "sha256:<ID>" };
   const p = (await apiPost(`/api/workloads/${w}/operations/preview`, { operationType, parameters })).payload;
   console.log(p.trustDomain, p.allowed, p.reason, p.confirmationPhrase);
   // stop unless trustDomain === "personal-sandbox" && allowed === true
   const c = await apiPost(`/api/workloads/${w}/operations`, {
     operationType, parameters, previewDigest: p.previewDigest,
     expectedRevision: p.expectedRevision, policyVersion: p.policyVersion });
   await ensureStepUp();
   const a = await apiPost(`/api/operations/${c.payload.operation_id}/approve`,
     { confirmation: p.confirmationPhrase });  // "deploy nodens-staging <first 12 hex of the ID>"
   console.log(c.status, a.status, a.payload);
   ```

   Poll `GET /api/operations/<operation_id>` until `succeeded`.
   `argus-domain-agent@personal-sandbox` refuses any revision that is not an
   exact line of `docker compose config --images`, then runs
   `up -d --pull never` and waits up to 60s for domain health.

   Staging may run or be stopped without affecting sandbox egress tooling;
   see [Typed-deploy projects in the sandbox firewall](#typed-deploy-projects-in-the-sandbox-firewall).
5. **Verify staging.** `curl -fsS https://oreochiserver.tail0a3a58.ts.net:8450/healthz`
   succeeds, and the operation ledger records the deploy as succeeded.
6. **Import the same image into production.**
   `sudo ./scripts/argus-image-import --domain personal-managed --image ghcr.io/pxm-0/nodens@sha256:<D>`.
   The printed `imageId` must equal the staging `<ID>`; stop if it differs.
   Run the same container-create probe against the `personal-managed` socket.
7. **Promotion PR.** Pin the same `sha256:<ID>` in
   `workloads/nodens-production/source/compose.yml`. On the first promotion,
   also allow `deploy`, `start`, `stop`, and `health` in that manifest's
   `operations` (every capability starts denied, `operation-not-capable`).
   Merge, then pull on the server.
8. **Deploy production.** Repeat step 4's API sequence with
   `w = "nodens-production"` and the same `targetRevision`; the preview must
   show `trustDomain` `personal-managed` and `allowed` `true`.
9. **Verify production.** `curl -fsS https://oreochiserver.tail0a3a58.ts.net:8451/healthz`.

### Rollback

Open a PR that reverts the affected pin to the previous ID, which is still
loaded in that domain. Merge it, pull on the server, and run
`workload.deploy` (step 4's API sequence) for that workload with the previous
ID. Check that `:8450` (staging) or
`:8451` (production) serves the previous build. Do not prune images in
`personal-sandbox` or `personal-managed` while their IDs are still rollback
targets. To take staging down without a revision change, run
`workload.stop` for `nodens-staging` the same way (`parameters: {}`; the
preview's `confirmationPhrase` is the approval text).

## Kadath staging (sandbox)

`kadath-staging` is a typed-deploy workload in `personal-sandbox` on bridge
`argus-kdth-stg`, served tailnet-only at `:8452`. It runs `postgres`, `api`,
`web` and `argus-ingress` (dialing `web:3000`). It has no `promotesTo`: the
live `kadath` workload is still a reconcile-only cutover project.

- **Ephemeral.** Postgres keeps its data on tmpfs and the API migrates on
  boot, so every restart starts from an empty database. Backup status is
  `stateless-by-design`. Staging holds demo data only.
- **Secrets.** The tracked compose names three Compose secret files under
  `/var/lib/argus/sandbox-secrets/kadath-staging/`. The kadath images (from
  kadath's `Publish images` workflow) read each `X_FILE` into `X` before any
  node process starts. The values exist only on the server, never in git, chat
  or command output.
- **Images.** `postgres` is imported from `docker.io/library/postgres@sha256`
  (allowlisted in `argus_common.ALLOWED_IMAGES`). `api` and `web` come from
  `ghcr.io/pxm-0/kadath-api` and `ghcr.io/pxm-0/kadath-web`. `argus-ingress`
  reuses the Caddy ID already loaded in `personal-sandbox`.

### One-time host setup (root shell, after the onboarding PR merges)

```bash
git -C /srv/argus pull --ff-only
/opt/argus/current/scripts/argus-release-install --sha <merged-sha>
# sudoers gains the :8452 serve line; install it as in docs/RUNBOOKS/sudo-narrowing.md
/opt/argus/current/scripts/argus-sudoers-render > /root/argus-operator.new
cmp /root/argus-operator.new /opt/argus/current/deploy/sudoers/argus-operator
visudo -cf /root/argus-operator.new && install -m 0440 -o root -g root /root/argus-operator.new /etc/sudoers.d/argus-operator && visudo -c
argus m1 sync                                   # preview
argus m1 sync --apply --confirm sha256:<plan-digest>
argus m1 verify

install -d -m 0711 -o root -g root /var/lib/argus/sandbox-secrets
install -d -m 0700 -o argus-personal-sandbox -g argus-personal-sandbox \
  /var/lib/argus/sandbox-secrets/kadath-staging
install -d -m 0700 -o argus-personal-sandbox -g argus-personal-sandbox \
  /var/lib/argus/sandbox-ingress/kadath-staging
( umask 022; cd /var/lib/argus/sandbox-secrets/kadath-staging
  pw="$(openssl rand -hex 24)"
  printf '%s' "$pw" > postgres_password
  printf 'postgres://kadath:%s@postgres:5432/kadath' "$pw" > database_url
  openssl rand -hex 32 > api_auth_token
  unset pw
  chown argus-personal-sandbox:argus-personal-sandbox postgres_password database_url api_auth_token
  chmod 0444 postgres_password database_url api_auth_token )
```

The files are `0444` so the non-root container users (`postgres`, `node`) can
read their bind mounts; the `0700` directory keeps them private on the host.

Apply the `personal-sandbox` firewall once so it renders the `argus-kdth-stg`
rule (see `docs/RUNBOOKS/sandbox-firewall-remediation.md`): `--plan`, check that
the only change is that rule, then `--apply --plan-digest <exact>` from the root
shell, then `--verify`. Until then reconciles report `egressPolicyDrift: true`.

### First release

1. Import all three images and note each printed `imageId`:
   `sudo ./scripts/argus-image-import --domain personal-sandbox --image <ref>` for
   `docker.io/library/postgres@sha256:0af65001d05296a2ead57ac4a6412433d8913d1bb5d0c88435a7d1e1ee5cb04b`,
   `ghcr.io/pxm-0/kadath-api@sha256:<A>` and `ghcr.io/pxm-0/kadath-web@sha256:<W>`.
   Run the container-create probe from the nodens release flow (step 1) for each.
2. Pin PR: replace the three `PENDING` lines in
   `workloads/kadath-staging/source/compose.yml` with `sha256:<ID>`. A deploy
   brings up the whole project, so all three must be pinned. Merge it, then
   `git -C /srv/argus pull --ff-only`.
3. Deploy with the nodens step 4 API sequence, `w = "kadath-staging"` and
   `targetRevision: "sha256:<web ID>"` (any pinned line matches; `web` is the
   manifest service).
4. Route, once: `sudo tailscale serve --bg --https=8452 unix:/var/lib/argus/sandbox-ingress/kadath-staging/upstream.sock`,
   then `tailscale serve status` (8452 tailnet only) and `tailscale funnel status` (empty).
5. Verify: `curl -fsS https://oreochiserver.tail0a3a58.ts.net:8452/` returns 200.

Later releases repeat steps 1 to 3 for the changed images. `workload.stop` takes
staging down; the next start comes back with an empty, freshly migrated database.

## Career-ops staging (sandbox) and production (managed)

The career-ops web dashboard reads and edits the operator's job-search data
(CV, tracker, reports, contacts). `career-ops-staging` runs in
`personal-sandbox` on bridge `argus-crop-stg`, tailnet-only at `:8453`;
`career-ops-production` runs in `personal-managed` on `argus-crop-prd`,
tailnet-only at `:8454`. Each runs `web` (image
`ghcr.io/pxm-0/career-ops-web`, built from `web/Dockerfile` in the private
repo `pxm-0/career-ops`) and `argus-ingress` dialing `web:3000`. Staging
`promotesTo` production, so releases use `argus release pin` and
`argus promote` exactly as nodens does.

- **No login.** The app has no accounts; the tailnet-only Serve route is the
  whole access control. Never Funnel, Cloudflare, or a public listener.
  `CAREER_OPS_WEB_ALLOWED_HOSTS=oreochiserver.tail0a3a58.ts.net` makes the
  server bind `0.0.0.0:3000` and lets its Host guard admit the tailnet name;
  the domain agent's `/healthz` probe sends `Host: localhost`, which the guard
  always admits.
- **View and track only.** Neither cell has egress, and the image has no
  Playwright Chromium, so AI evaluation, portal scans and PDF export do not
  work here. Those run from the career-ops CLI on the host (below).
- **Images.** The package is private. `argus-image-import` pulls with the
  existing classic `read:packages` token in `/etc/argus/registry`, which reads
  every `pxm-0` package; if the pull is refused, rotate it per
  `docs/RUNBOOKS/ghcr-token-rotation.md`. `argus-ingress` reuses the Caddy ID
  already loaded in both cells.

### Design decisions (operator, 2026-12-02)

| Question | Decision |
| --- | --- |
| Where the career data lives | On the server, as its primary home. Production binds `/var/lib/argus/managed-data/career-ops-production` read-write at `/data` (`CAREER_OPS_ROOT`). |
| How the CLI reaches the same data | The directory is owned by `oreo`; POSIX ACLs give the container's `node` user (the prod cell's subordinate UID + 999) `rwx`, and default ACLs keep every new file read-write for both. The operator runs the career-ops CLI over SSH as `oreo` with `CAREER_OPS_ROOT` pointing at that directory. |
| Staging data | Synthetic only, in a cell-owned `/var/lib/argus/sandbox-data/career-ops-staging`. Real career data never enters `personal-sandbox`. |
| Backup | Production is `sensitive`, with a nightly, age-encrypted file backup of the data directory (hastur pattern: keep 14, freshness alert, restore drill); see `docs/BACKUP_AND_RESTORE.md`. Real data is not migrated to the server until that backup has run and a restore drill passed. |
| Ports | `:8453` staging, `:8454` production. |

Rejected: running the CLI as a container in the prod cell (no egress there,
and starting it needs raw Docker on the cell socket); a typed "run CLI"
operation (a large new feature that still has no egress); two copies with a
sync (two writers, conflicts, and the server stops being the primary copy).

**Threat-model cost of the shared directory** (recorded in
[`TRUST_SPLITS.md`](TRUST_SPLITS.md#residual-risks)): the prod web container
can write files that `oreo`'s CLI later reads. `oreo` has broad sudo and the
CLI runs an AI agent with egress, so a compromised web container could plant
content or symlinks aimed at that agent. Accepted because the route is
tailnet-only with no egress from the cell, the image is the operator's own
build pinned by digest, and job postings the CLI reads are untrusted input
anyway. A file the app re-`chmod`s can drop out of the ACL mask; restore it
with the `setfacl` line below.

### One-time host setup (root shell, after the onboarding PR merges)

```bash
git -C /srv/argus pull --ff-only
/opt/argus/current/scripts/argus-release-install --sha <merged-sha>
# sudoers gains the :8453/:8454 serve lines and the career-ops-staging
# promote-evidence line; install it as in docs/RUNBOOKS/sudo-narrowing.md
/opt/argus/current/scripts/argus-sudoers-render > /root/argus-operator.new
cmp /root/argus-operator.new /opt/argus/current/deploy/sudoers/argus-operator
visudo -cf /root/argus-operator.new && install -m 0440 -o root -g root /root/argus-operator.new /etc/sudoers.d/argus-operator && visudo -c
argus m1 sync                                   # preview
argus m1 sync --apply --confirm sha256:<plan-digest>
argus m1 verify

# Ingress sockets
install -d -m 0700 -o argus-personal-sandbox -g argus-personal-sandbox \
  /var/lib/argus/sandbox-ingress/career-ops-staging
install -d -m 0700 -o argus-personal-managed -g argus-personal-managed \
  /var/lib/argus/managed-ingress/career-ops-production

# Data directories. The image runs as node (1000:1000), which a rootless
# cell maps to <its subordinate range start> + 999 on the host.
node_id() { awk -F: -v u="$1" '$1 == u { print $2 + 999 }' "$2"; }
s_uid=$(node_id argus-personal-sandbox /etc/subuid); s_gid=$(node_id argus-personal-sandbox /etc/subgid)
m_uid=$(node_id argus-personal-managed /etc/subuid); m_gid=$(node_id argus-personal-managed /etc/subgid)
echo "$s_uid $s_gid $m_uid $m_gid"   # four numbers, each above 100000; stop otherwise
install -d -m 0711 -o root -g root /var/lib/argus/sandbox-data /var/lib/argus/managed-data
install -d -m 0700 -o "$s_uid" -g "$s_gid" /var/lib/argus/sandbox-data/career-ops-staging
install -d -m 0770 -o oreo -g oreo /var/lib/argus/managed-data/career-ops-production
# setfacl is in the acl package
setfacl -m "u:$m_uid:rwx,d:u:$m_uid:rwx,d:u:oreo:rwx,d:g::---,d:o::---,d:m::rwx" \
  /var/lib/argus/managed-data/career-ops-production
getfacl -p /var/lib/argus/managed-data/career-ops-production
namei -l /var/lib/argus/managed-data/career-ops-production   # oreo can search every parent
```

Seed staging with synthetic data from a career-ops checkout on the server.
As `oreo`: `node seed-fixture.mjs /tmp/career-ops-seed`. Then as root:

```bash
cp -a /tmp/career-ops-seed/. /var/lib/argus/sandbox-data/career-ops-staging/
chown -R "$s_uid:$s_gid" /var/lib/argus/sandbox-data/career-ops-staging
rm -rf /tmp/career-ops-seed
```

Apply the `personal-sandbox` firewall once so it renders the `argus-crop-stg`
rule (see `docs/RUNBOOKS/sandbox-firewall-remediation.md`): `--plan`, check that
the only change is that rule, then `--apply --plan-digest <exact>` from the root
shell, then `--verify`. `personal-managed` is unchanged until the first
promotion enables `deploy` there, which makes `argus-crop-prd` a typed project;
apply that cell's firewall the same way after the promotion PR is pulled.

### First release (staging)

1. `argus release pin career-ops-staging --image ghcr.io/pxm-0/career-ops-web@sha256:c5691dc1fb490da25a657b92a92780070e400fb7d25bb07965d4d863d8323f7b`
   imports the image into `personal-sandbox` and opens the pin PR. Run the
   container-create probe from the nodens release flow (step 1) on the printed
   ID. Merge, then `git -C /srv/argus pull --ff-only`.
2. Deploy with the nodens step 4 API sequence, `w = "career-ops-staging"` and
   `targetRevision: "sha256:<web ID>"`.
3. Route, once: `sudo tailscale serve --bg --https=8453 unix:/var/lib/argus/sandbox-ingress/career-ops-staging/upstream.sock`,
   then `tailscale serve status` (8453 tailnet only) and `tailscale funnel status` (empty).
4. Verify: `curl -fsS https://oreochiserver.tail0a3a58.ts.net:8453/` returns 200;
   in a browser, change one tracker status and check it lands in
   `/var/lib/argus/sandbox-data/career-ops-staging` (the Origin guard admits the
   app's own same-origin writes).

### Production

The manifest backup status is `configured` (smoke refuses a typed-deploy
workload whose status is `planned`); it becomes `ok` after the restore drill
in step 6.

1. `argus promote career-ops-staging career-ops-production` imports the same
   digest into `personal-managed` and opens the promotion PR. In that PR also
   allow `deploy`, `start`, `stop` and `health` in
   `workloads/career-ops-production/manifest.json`. Merge, pull, and apply the
   `personal-managed` firewall for `argus-crop-prd`.
2. Deploy with the step 4 API sequence, `w = "career-ops-production"`; the
   preview must show `trustDomain` `personal-managed` and `allowed` `true`.
3. Route, once: `sudo tailscale serve --bg --https=8454 unix:/var/lib/argus/managed-ingress/career-ops-production/upstream.sock`;
   `tailscale funnel status` stays empty.
4. Verify: `curl -fsS https://oreochiserver.tail0a3a58.ts.net:8454/` returns 200.
5. Install the nightly backup (it needs the running container, so not before
   step 2), as in `docs/BACKUP_AND_RESTORE.md` "Career-ops file backup", and
   start one run by hand to prove it.
6. Move the data from the Mac into
   `/var/lib/argus/managed-data/career-ops-production` as `oreo` (a separate,
   later step), re-run the `setfacl` line with `-R` so copied files carry the
   ACLs, run the backup once more, and do the restore drill. Then a PR sets
   the manifest backup status to `ok` with `restoreTested: true`.

Rollback is the nodens one: revert the pin, pull, and deploy the previous ID,
or run `workload.stop`. The data directory is never touched by a deploy.
