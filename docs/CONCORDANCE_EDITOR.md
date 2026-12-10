# Concordance editor onboarding

The private editor runs as two typed-deploy workloads:
`concordance-editor-staging` (`personal-sandbox`, tailnet `:8457`) promotes to
`concordance-editor` (`personal-managed`, tailnet `:8458`). The editor never gets
a public route (D032). Prod adds only the D033 identity bridge
(`argus-ccde-idp`, control plane only, DNS and TCP 443). Prod allows
deploy, start, stop and health since the first promotion PR; the Postgres dump
and restore drill is in `docs/BACKUP_AND_RESTORE.md`.

## Shape

- **Services:**
  - `postgres` keeps its data at `<data>/postgres`.
  - `control-plane` runs migrations on boot, then serves Next.js on `:3000`
    behind `argus-ingress`.
  - `publisher` builds releases into the archive's release tree. Each stage
    writes the tree of its own archive workload: D032 one-way release boundary.
  - `runner` renders in process (`RENDER_MODE=local`) and has no Docker
    socket.
- **Images:**
  - `ghcr.io/pxm-0/concordance-{control-plane,publisher,runner}` come from
    Concordance's `images` workflow. They read `X_FILE` into `X`, and run as
    non-root without pnpm.
  - `postgres` and the ingress Caddy reuse the IDs the cells already hold.
- **Pins:** pin all three from one build in one PR:
  `argus release pin concordance-editor-staging --image <control-plane ref>
  --image <publisher ref> --image <runner ref>`. `argus promote
  concordance-editor-staging` then carries every `ghcr.io/pxm-0` pin to prod.
  Deploys take the control-plane ID.
- **Secrets and per-stage values:** files under
  `/var/lib/argus/<side>-secrets/<workload>/`:
  - `app_origin`
  - `public_base_url`
  - `better_auth_secret`
  - `bootstrap_token`
  - `database_url`
  - `postgres_password`

  `promote` masks secret refs, so the two compose files stay identical.

## One-time host setup (root shell, staging)

The cell's Docker is rootless: container uid `N` is host uid
`subuid_start + N - 1`. The writable binds must belong to the mapped users:

- `postgres`: uid 999
- `node`: uid 1000, the publisher
- `renderer`: uid 10001

```bash
w=concordance-editor-staging cell=argus-personal-sandbox
base=$(awk -F: -v u="$cell" '$1==u{print $2}' /etc/subuid)
map() { echo $((base + $1 - 1)); }
install -d -m 0700 -o "$cell" -g "$cell" /var/lib/argus/sandbox-secrets/$w /var/lib/argus/sandbox-ingress/$w
install -d -m 0755 -o root -g root /var/lib/argus/sandbox-data/$w
install -d -m 0700 -o "$(map 999)" -g "$(map 999)" /var/lib/argus/sandbox-data/$w/postgres
install -d -m 0755 -o "$(map 10001)" -g "$(map 10001)" /var/lib/argus/sandbox-data/$w/storage
# The archive staging release tree: the publisher writes it, nginx reads it.
chown "$(map 1000)":"$(map 1000)" /var/lib/argus/sandbox-data/concordance-archive-staging
chmod 0755 /var/lib/argus/sandbox-data/concordance-archive-staging
( umask 022; cd /var/lib/argus/sandbox-secrets/$w
  pw="$(openssl rand -hex 24)"
  printf '%s' "$pw" > postgres_password
  printf 'postgres://archive:%s@postgres:5432/archive' "$pw" > database_url
  unset pw
  openssl rand -hex 32 | tr -d '\n' > better_auth_secret
  openssl rand -hex 24 | tr -d '\n' > bootstrap_token
  printf 'https://oreochiserver.tail0a3a58.ts.net:8457' > app_origin
  printf 'https://oreochiserver.tail0a3a58.ts.net:8455' > public_base_url
  chown "$cell":"$cell" ./*
  chmod 0444 ./* )
```

Then pull, install the release and sudoers, and sync as in
`docs/ARGUS_M5_WORKLOAD_CUTOVER.md` (kadath-staging host setup). Plan, review
and apply the `personal-sandbox` firewall. The only change should be the
`argus-ccde-stg` rule.

## First staging release

1. Import the images into `personal-sandbox` with `argus-image-import`:
   - the control-plane, publisher and runner digests that Concordance's
     `images` run printed;
   - `postgres` and Caddy only if the cell lacks them.
2. Pin PR: replace the three `PENDING` lines in both editor compose files. Use
   the image IDs; the comment keeps the GHCR reference.
3. Deploy `concordance-editor-staging` with the control-plane ID as the
   revision. This needs the bootstrap token and TOTP, so the operator runs it.
4. Route: `tailscale serve --bg --https=8457 unix:/var/lib/argus/sandbox-ingress/concordance-editor-staging/upstream.sock`.
   Check `tailscale funnel status` is empty.
5. Verify:
   - `/login` returns 200.
   - Create the administrator with the bootstrap token, then empty
     `bootstrap_token` and redeploy.
   - Publish a sample paper and check that the archive on `:8455` serves it.

Prod setup mirrors this with `managed-*` paths, `:8458`,
`public_base_url=https://concordance.nodens.dev` and the `personal-managed`
firewall (D033 rollout step 4). It waits for the promotion PR.
