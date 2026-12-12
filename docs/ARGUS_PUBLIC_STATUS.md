# Public status page: threat model, plan and rollback

Decision: [D035](ARGUS_V1_DECISIONS.md), which supersedes D034.
[ARGUS_OPERATOR_ROUTE.md](ARGUS_OPERATOR_ROUTE.md) stays as the record of the
listener socket and ingress rule this page reuses. This document is public, so
it describes controls and failure modes in general terms only: no addresses,
ports, credentials or live weaknesses.

## What becomes reachable

`https://argus.nodens.dev`, for anyone, with no login:

- the status page (one static directory: an HTML file and its script);
- `/api/public-status`: the workloads named in `config/argus/public-status.json`
  under their listed labels, each with health, the time of the last check and
  whether its running image matches its pin; how many workloads are not listed;
  the number of open alerts; host uptime, load, and CPU, memory and root-disk
  percentages.

Not reachable: the dashboard and its files, `/api/dashboard-state`,
`/api/metrics`, every other API path, sign-in, sessions, operations, logs,
backups, access changes, migrations, workloads, the host.

## Path of a request

```text
anyone -> Cloudflare edge (TLS) -> named tunnel (outbound from the host)
       -> cloudflared -> unix socket -> public listener
       -> status directory  or  /api/public-status -> allowlisted document
```

## Threats and controls

| Threat | Control |
| --- | --- |
| A new field in the dashboard state leaks through | The endpoint builds a new document from named fields and never copies the state. A test pins the exact keys at every level and fails on any other. |
| A private workload appears by name | Only workloads in the reviewed public list appear, under the label that list gives. Unlisted ones are counted, never named. Adding one is a reviewed config change. |
| Details hide inside allowed fields | Health is one of four fixed words, sync is true, false or unknown, times are UTC timestamps, host figures are rounded numbers. No free text from the state is passed on, and a failure answers a fixed 503 body. A test feeds a state sample and checks that no digest, address, path or identity survives. |
| Dashboard files served by mistake | The listener's root is the status directory, which holds only the page (a test pins its contents); the dashboard's directory is not under it. Every other API path answers 404. Enabling the route fails if any of a list of private paths answers 200, or, without Access in front, anything but 404. |
| Someone changes state through the hostname | Only `GET` and `HEAD` pass. Cookies and identity headers are dropped and the proxy credential is never added, so no session can exist. The one API path is read-only. |
| Load from the internet on the control API | The API builds the document at most once every 10 seconds and serves that copy to every request in between, so a flood costs one build per window. Cloudflare sits in front. |
| Route promoted to a workload's public route | It stays out of `publicAllowlist`; the ingress check accepts the hostname only as the declared route with its own socket. |
| Connector compromise reaches the control plane | The connector still gains one socket and no other path, and that socket now answers only public data. |

Residual risks:

- The page tells anyone which listed services exist, whether they are up and how
  busy the host is. An attacker learns when something is down.
- Cloudflare terminates TLS. A compromise of Cloudflare or the Cloudflare account
  can change what visitors see, but cannot reach past the socket.
- The control API answers one path to the internet through the listener. A bug
  in that handler is reachable without a login.

## Plan

Each step is one PR or one operator action, verified before the next. Nothing
changes for visitors before step 3.

- [ ] 1. Accept D035; amend the hard rules in `CLAUDE.md`, `docs/PR_WORKFLOW.md`,
      the PR template, the PR guard, `docs/CLOUDFLARE.md` and
      `docs/NODENS_PUBLIC_ROUTE.md`. Verify: the guard accepts the new route line
      and still rejects wider ones.
- [ ] 2. Build `/api/public-status` and its public list, the status page, the
      listener change, and an activation probe that expects the page instead of
      an Access refusal. Remove the dashboard's view-only branch, which nothing
      serves any more. Verify: field-allowlist and listener tests; on the server,
      the socket checks in the D035 verification list while Access is still on.
- [ ] 3. Operator: remove the Cloudflare Access application for
      `argus.nodens.dev`. Verify: an unauthenticated probe returns the page, and
      the 404 paths hold through Cloudflare.
- [ ] 4. Cleanup PR: remove the Access token check (`/api/access/verify`, its
      module, config and tests), which nothing calls after step 3.

Out of scope: operations or sign-in through this hostname, any field not listed
in D035, other hostnames.

## Rollback

- Fast: add the Cloudflare Access application back. The page is behind a login
  again and nothing else changes.
- Full: `scripts/argus-cloudflare-activate operator-route disable` removes the
  ingress rule. The hostname then matches the 404 catch-all and the public
  routes keep serving.
- Back to D034's view: revert the build PR, reinstall the listener and add Access
  back. This works only until step 4 lands.
