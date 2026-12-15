# Read-only operator route: threat model, plan and rollback

Decision: [D034](ARGUS_V1_DECISIONS.md) (accepted; live since 2026-12-11, see Rollout record). Superseded by D035: see [ARGUS_PUBLIC_STATUS.md](ARGUS_PUBLIC_STATUS.md). This file remains the record of the listener, socket and ingress the status page reuses. The Access token check it describes (`/api/access/verify`, `/etc/argus/access.env`) was removed after Access came off on 2026-12-15 (#545). This
document is public, so it describes controls and failure modes in general terms
only: no addresses, ports, credentials or live weaknesses.

## What becomes reachable

`https://argus.nodens.dev`, for the operator only: the dashboard's pages and its
read-only state (workload manifests including backup settings, routes and private
network addresses, exposure, alerts, recent audit events with actor identities,
image and operation status, topology and host metrics).

Not reachable: sign-in, sessions, operations, container logs, backup contents or
actions, access changes, migrations, workloads, the host.

## Path of a request

```text
operator -> Cloudflare edge (TLS, Access) -> named tunnel (outbound from the host)
         -> cloudflared -> unix socket -> read-only proxy listener
         -> token check (every request) -> dashboard files / read-only API
```

## Threats and controls

| Threat | Control |
| --- | --- |
| Access application removed, misconfigured or widened | The origin verifies the Access token itself and admits only the one configured operator email, which must also be an enabled owner. Removing the application leaves requests without a token, which are refused. |
| Client forges a tailnet identity through Cloudflare | The listener drops client identity headers and cookies and never adds the proxy credential, so the API cannot treat the request as an operator session. |
| Someone changes state through the public hostname | Only `GET` and `HEAD` pass the listener, and no session can be created on it. |
| Connector compromise reaches the control plane | The connector gains one socket and no other path. Without a valid Access token that socket refuses everything. Its loopback and private-network egress stays denied. |
| Operator route promoted to public | It is not in `publicAllowlist`, so policy and activation have no public state for it. The ingress check accepts the hostname only as the declared operator route. |
| Estate details cached at the edge | The listener sends `Cache-Control: no-store`. |
| Signing keys cannot be fetched or have rotated | The check fails closed. The tailnet path is unaffected. |

Residual risks:

- Cloudflare terminates TLS and issues the Access token. A compromise of
  Cloudflare, the Cloudflare account or the operator's Access identity can read
  the dashboard. It cannot operate Argus.
- The read-only state describes the estate and would help an attacker plan.
- The connector, which also serves the public routes, now sits in front of a
  control-plane listener. The token check is what contains that.

## Plan

Each step is one PR and is verified before the next. Nothing is reachable before
step 4.

- [x] 1. Accept D034; amend the hard rules in `CLAUDE.md`, `docs/PR_WORKFLOW.md`,
      the PR template, the PR guard and `docs/NODENS_PUBLIC_ROUTE.md`.
      Verify: the guard accepts the new route line and still rejects others.
- [x] 2. Token check in the control API (`GET /api/access/verify`). Argus core
      is standard-library only, so signatures are checked by the system's
      `openssl`, never by hand-written code. The algorithm is pinned; issuer,
      audience and key URL come from server config, never from the token; key
      fetches have a short timeout and rate-limited refresh; missing or unsafe
      config disables only this check, never API startup. Verify: tests for each
      refused case and the allowed one; on the server, after deploy, it runs under
      the API unit's hardening.

      Server config is optional until step 4: `/etc/argus/access.env`
      (root-owned, mode 0600) with `ARGUS_ACCESS_TEAM` (the team name before
      `.cloudflareaccess.com`), `ARGUS_ACCESS_AUD` (the application's audience
      tag) and `ARGUS_ACCESS_OPERATOR` (the operator's email). Do not copy the
      repository's API unit over the installed one, which carries local settings;
      add a drop-in instead
      (`/etc/systemd/system/argus-control-api.service.d/access.conf` holding
      `[Service]` and `EnvironmentFile=-/etc/argus/access.env`), reload systemd and
      restart the API.
- [x] 3. Read-only socket listener, generated next to the tailnet one. It runs
      the token check (`forward_auth`) in one `route` block ahead of both the
      static files and the API proxy; a non-2xx answer or an unreachable API
      refuses. Of the API it proxies only `/api/dashboard-state` and
      `/api/metrics`; the dashboard never asks for a session here. The socket sits in its
      own directory, open only to the proxy and the connector (explicit group and
      mode), and the connector unit binds only that directory. The dashboard hides
      controls on this route. Verify: on the server, refused methods, and a static
      file and an API path both refused without a token; the tailnet dashboard
      behaves as before.
- [x] 4. Operator route in the exposure config, accepted by doctor, reconcile,
      smoke and activation (which checks the whole ingress), only with the route's
      socket as its service; activation and rollback steps. The operator creates
      the Access application first, then the ingress rule and DNS record. Verify:
      the D034 verification list, and an existing public route still activates.

Out of scope: any operation or sign-in through this hostname, a public stage,
other operators, other hostnames.

Operator prerequisite: the Access identity must be the same email address as the
owner entry the API already trusts, or step 2 needs an explicit mapping.

## Rollout record

2026-12-11, on `oreochiserver`:

- Without a valid token the listener's socket refused pages, files and both data
  paths (403), and refused writes (405). The tailnet dashboard kept answering.
- Unauthenticated requests to the hostname were sent to the Access login; the
  operator signed in and confirmed the dashboard, so the origin accepted a real
  token under the API unit's hardening.
- Doctor and the connector smoke check passed with the route on.
- Rollback rehearsed: `disable` removed the rule (the hostname then matched the
  404 catch-all) while the public routes answered normally after the restart.
  `enable` restored it, and the operator confirmed again.

## Installing the listener (step 3)

Run on the server by the operator, after the step 3 pull request is merged.
Nothing becomes reachable from outside: there is no ingress rule or DNS record
until step 4.

First install the merged commit as a release
([root-owned release](RUNBOOKS/root-owned-release.md)); an older release would
regenerate the dashboard without view-only mode. Then regenerate the dashboard
and the listener config:

```bash
cd /srv/argus && git pull --ff-only && python3 control-plane/dashboard/generate_dashboard.py && python3 scripts/argus-caddy-dashboard-plan
```

Add the listener. The previous `Caddyfile` comes back if the new one does not
validate or reload, so a later restart of the proxy cannot fail on it:

```bash
cd /srv/argus && sudo bash -euo pipefail <<'EOF'
install -d -o caddy -g cloudflared -m 2750 /var/lib/argus/operator-ingress
backup="/etc/caddy/Caddyfile.backup.$(date +%Y%m%d-%H%M%S)"
cp /etc/caddy/Caddyfile "$backup"
install -m 0644 caddy/operator.Caddyfile /etc/caddy/ArgusOperator.Caddyfile
grep -qx 'import ArgusOperator.Caddyfile' /etc/caddy/Caddyfile ||
  printf '\nimport ArgusOperator.Caddyfile\n' >>/etc/caddy/Caddyfile
if ! { caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile && systemctl reload caddy; }; then
  cp "$backup" /etc/caddy/Caddyfile
  echo 'FAILED: previous Caddyfile restored' >&2
  exit 1
fi
EOF
```

Let the connector see the socket, with a drop-in so the installed unit is not
overwritten. The restart drops the public routes briefly:

```bash
sudo install -d /etc/systemd/system/cloudflared.service.d && printf '[Service]\nBindReadOnlyPaths=-/var/lib/argus/operator-ingress\n' | sudo tee /etc/systemd/system/cloudflared.service.d/operator.conf && sudo systemctl daemon-reload && sudo systemctl restart cloudflared && systemctl is-active cloudflared
```

Check (expected: `403`, `403`, `405`, `200`, and a socket owned
`caddy:cloudflared` with mode `660`):

```bash
S=/var/lib/argus/operator-ingress/dashboard.sock
sudo curl -s -o /dev/null -w '%{http_code}\n' --unix-socket $S http://argus.nodens.dev/
sudo curl -s -o /dev/null -w '%{http_code}\n' --unix-socket $S http://argus.nodens.dev/api/dashboard-state
sudo curl -s -o /dev/null -w '%{http_code}\n' --unix-socket $S -X POST http://argus.nodens.dev/
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8088/
sudo stat -c '%U:%G %a' $S
```

## Turning on the route (step 4)

In this order, after the step 4 pull request is merged and installed as a
release. Until the last command, `argus.nodens.dev` only reaches the tunnel's 404.

1. **Access application** (Cloudflare Zero Trust, Access, Applications, add a
   self-hosted application): domain `argus.nodens.dev`; one Allow policy whose
   only include is the operator's email address. Note the application's audience
   (AUD) tag and the team name before `.cloudflareaccess.com`.
2. **Server settings.** Put the three lines from step 2 above in
   `/etc/argus/access.env`, add the drop-in and restart the API:

   ```bash
   sudo install -m 0600 -o root -g root /dev/null /etc/argus/access.env && sudoedit /etc/argus/access.env
   ```

   ```bash
   sudo install -d /etc/systemd/system/argus-control-api.service.d && printf '[Service]\nEnvironmentFile=-/etc/argus/access.env\n' | sudo tee /etc/systemd/system/argus-control-api.service.d/access.conf && sudo systemctl daemon-reload && sudo systemctl restart argus-control-api
   ```

3. **DNS record** (Cloudflare, DNS): a proxied `CNAME` named `argus`, with the
   same `<tunnel-id>.cfargotunnel.com` target as the existing `concordance`
   record.
4. **Ingress rule.** First bring the checkout up to date, so smoke and doctor
   know the route. The command runs from the root-owned release, adds the rule,
   requires Access to refuse an unauthenticated request, then asks you to confirm
   you can open the dashboard. If either fails, or you interrupt it, it removes
   the rule:

   ```bash
   git -C /srv/argus pull --ff-only && sudo /opt/argus/current/scripts/argus-cloudflare-activate operator-route enable
   ```

Turn it off with the same command and `disable`. Disable it before installing a
release older than step 4, or workload activation will refuse the ingress.

## Rollback

Each of the first two steps alone stops traffic.

1. `sudo /opt/argus/current/scripts/argus-cloudflare-activate operator-route
   disable` removes the ingress rule and restarts the connector (public routes
   drop briefly).
2. Remove the `import ArgusOperator.Caddyfile` line (before or together with the
   imported file, never after), validate, and reload the proxy.
3. Remove the DNS record and the Access application.
4. Revert the operator route and rule changes through a pull request.

The tailnet dashboard is not touched at any stage.
