# Public Argus showcase: threat model, plan and rollback

Decision: [D035](ARGUS_V1_DECISIONS.md) (proposed). This document is public, so it
describes controls and failure modes in general terms only: no addresses, ports,
credentials or live weaknesses.

## Purpose

Professional presence: anyone can open `https://argus.nodens.dev` and see that
Argus exists, what it does and that the estate it runs is healthy. It is a
showcase, not a window into the control plane. Nobody operates anything through
it, and it shows nothing an attacker could use to plan.

## What becomes public

A static, generated page and its data file, built from an explicit allowlist:

- curated text from reviewed config (`config/argus/public-showcase.json`): what
  Argus is, the public projects it runs, and links to already public sites;
- coarse live status: for each workload the operator lists as public-safe, a
  display name and `operational`, `degraded` or `down`; an overall estate status;
  uptime percentages over coarse windows; the time of the last update, rounded.

Never public: the operator dashboard and its scripts, the control API, sign-in,
sessions, operations, logs, private network addresses, ports, internal routes,
workload ids, trust domains, topology, host metrics, backup settings, audit
events or identities, image digests, paths, and anything secret-shaped.

## Path of a request

```text
visitor -> Cloudflare edge (TLS) -> named tunnel (outbound from the host)
        -> cloudflared -> unix socket -> static file listener
        -> the current checksum-verified showcase directory
```

The listener only serves files. It has no reverse proxy to the API or the
dashboard, so there is no request a visitor can send that reaches Argus itself.

## Threats and controls

| Threat | Control |
| --- | --- |
| Private detail leaks into the page | The projection copies named fields only, never whole objects. A disclosure scanner rejects private-address, port, path, workload-id, trust-domain, audit, backup, `/api/` and secret-shaped strings, raw or encoded. A failed scan publishes nothing and keeps the previous artifact. |
| Visitor reaches the control plane | The public listener serves a static directory and has no proxy. Every path outside the artifact returns `404`. The control API's operations and sign-in stay tailnet-only. |
| Live status reveals an outage window an attacker can use | Status is coarse and delayed (rounded update time, three states), and lists only workloads marked public-safe. |
| The operator view is mistaken for the showcase | They use different listeners and hostnames (see Plan). The showcase never falls back to the operator UI when its artifact is missing; it serves the last good artifact or a static "status unavailable" page. |
| Showcase promoted into a workload route | It is declared as its own showcase route in the exposure config, apart from `publicAllowlist` and the operator route, and policy accepts only a static directory as its service. |
| Scraping, caching and indexing | Everything shown is meant to be public, so caching is allowed; nothing is shown that would matter if cached forever. |
| Defacement through the connector | The connector gets read access to one socket. The artifact directory is written only by the projection job, read-only to the proxy, and checksum-verified before the pointer switches. |

Residual risks:

- The page confirms Argus and the listed projects exist and roughly how healthy
  they are. That is the point of it.
- Cloudflare terminates TLS and could alter what visitors see.

## Plan

Each step is one PR and is verified before the next. Nothing new is reachable
before step 4.

- [ ] 1. Accept D035; amend the hard rules in `CLAUDE.md` and
      `docs/PR_WORKFLOW.md`. Verify: review.
- [ ] 2. Public projection and disclosure scanner
      (`scripts/argus_public_projection.py`, as sketched in
      `ARGUS_M5_OPERATIONS_CONTROL_PLANE.md`): allowlisted text, coarse status,
      immutable artifact directory with checksums, a timer that refreshes it.
      Verify: tests that every forbidden category is rejected, raw and encoded,
      and that a failed scan keeps the previous artifact; a preview of the page.
- [ ] 3. Static showcase listener on its own socket, serving only the current
      artifact, `404` for everything else, no proxy. Verify: on the server,
      `/api/` paths and dashboard files answer `404` on the socket, writes are
      refused, the tailnet dashboard behaves as before.
- [ ] 4. Route change and activation. The D034 operator view moves to its own
      hostname, `ops.nodens.dev`, behind the same Access application and token
      check; `argus.nodens.dev` drops Access and points at the showcase socket.
      Verify: an anonymous request to `argus.nodens.dev` gets the page and `404`
      for `/api/dashboard-state`; `ops.nodens.dev` still sends visitors to the
      Access login; an existing public route still activates.

Out of scope: any control, sign-in, comments or forms on the showcase; the full
operator view without Access; other hostnames.

## Rollback

1. Point `argus.nodens.dev` back at the tunnel's `404` (remove its ingress rule)
   and restart the connector. The public routes drop briefly.
2. Remove the showcase listener's import from the proxy config, validate, reload.
3. Revert the route and rule changes through a pull request.

The tailnet dashboard and the operator view are not touched by any of these.
