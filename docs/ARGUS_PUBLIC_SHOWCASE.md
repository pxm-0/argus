# Public view-only dashboard: threat model, plan and rollback

Decision: [D035](ARGUS_V1_DECISIONS.md) (proposed). This document is public, so it
describes controls and failure modes in general terms only: no addresses, ports,
credentials or live weaknesses.

## Purpose

Professional presence: anyone can open `https://argus.nodens.dev` and see the
real Argus control plane at work, in view-only mode. Visitors see the same
dashboard the operator uses, with every private detail removed and every
control hidden. Nobody operates anything through it.

## What becomes public

The dashboard's own files (page, script, styles, icons) and two generated data
files, built field by field from an allowlist and refreshed every two minutes:

- workloads: id, display name, description, kind, lifecycle, stage link,
  trust domain, desired and effective access, privacy class, whether a tailnet
  route exists, a public hostname only when it is already a D027/D032 public
  route, coarse health (from the alert evaluator), backup and migration status
  words, and the last action and result with its time;
- topology: the containment graph of host, trust domains and workloads, with the
  host shown as "Host";
- open alert kinds and severities, without their subjects or details;
- recent audit events: time, workload, action and result, without actor;
- estate evidence status and blocker codes, without source identifiers;
- host load: CPU, memory and disk percentages and load averages.

Never public: the control API, sign-in, sessions and operations; private network
addresses, ports, private URLs, paths and mounts; the machine's name; actor
identities and emails; alert subjects and details; backup locations, volumes and
settings; image digests; process, network-interface and container details;
anything secret-shaped.

## Path of a request

```text
visitor -> Cloudflare edge (TLS) -> named tunnel (outbound from the host)
        -> cloudflared -> unix socket -> static file listener
        -> the current checksum-verified public directory
```

The listener only serves files. The two paths the dashboard asks for its data
are answered from the sanitised files; every other API path answers `404`. There
is no reverse proxy, so no visitor request reaches the control API.

## Threats and controls

| Threat | Control |
| --- | --- |
| Private detail leaks into the data | The projection copies named fields only, through typed helpers that drop free text which looks private. A disclosure scanner then rejects addresses, IPv6, internal domains, host:port, paths, URLs, emails, the machine's name and secret-shaped values, raw, HTML-, percent- and base64-decoded. A refused build publishes nothing and keeps the previous artifact. |
| Private detail hard-coded in the dashboard itself | The dashboard hides its API address and backup path when it renders public data; a test pins this. Dashboard files come from the reviewed generator, not from runtime. |
| Visitor reaches the control plane | The listener has no proxy and no session. Operations and sign-in stay tailnet-only. |
| Visitor sees or uses controls | The page runs in view-only mode on this hostname: session, operation, stage and registration controls are hidden, and the API they would call is not reachable. |
| Live state helps an attacker time an attack | Health and alerts are coarse (kind and severity, no subjects), times are rounded to the minute, and the data lags by up to two minutes. |
| The operator view is mistaken for the public one | They use different listeners and hostnames (see Plan). The public listener never falls back to the operator listener. |
| Public route promoted into a workload route | It is declared as its own route in the exposure config, apart from `publicAllowlist` and the operator route, and accepts only the public directory's socket as its service. |
| Defacement through the connector | The connector reads one socket. The directory is written only by the projection job, read-only to the proxy, and checksum-verified before `current` switches. |

Residual risks:

- The page shows how the estate is organised: workload names, trust domains,
  access levels and health. That is the point of it, and it is what the operator
  chose to show.
- Cloudflare terminates TLS and could alter what visitors see.

## Plan

Each step is one PR and is verified before the next. Nothing new is reachable
before step 4.

- [ ] 1. Accept D035; amend the hard rules in `CLAUDE.md` and
      `docs/PR_WORKFLOW.md`. Verify: review.
- [ ] 2. Sanitised projection, disclosure scanner and dashboard public mode
      (`scripts/argus_public_projection.py`, a two-minute timer). Verify: tests
      that each private value is dropped and each forbidden category is refused,
      raw and encoded; a failed scan keeps the previous artifact; a preview of the
      page with sanitised data.
- [ ] 3. Static listener on its own socket, serving only the current public
      directory, mapping the two data paths to the sanitised files, `404` for
      everything else, no proxy. Verify: on the server, other `/api/` paths answer
      `404` on the socket, writes are refused, the tailnet dashboard behaves as
      before.
- [ ] 4. Route change and activation. The D034 operator view moves to its own
      hostname, `ops.nodens.dev`, behind the same Access application and token
      check; `argus.nodens.dev` drops Access and points at the public socket.
      Verify: an anonymous request to `argus.nodens.dev` gets the page and only
      sanitised data; `ops.nodens.dev` still sends visitors to the Access login;
      an existing public route still activates.

Out of scope: any control, sign-in, comments or forms on the public route; the
unsanitised state without Access; other hostnames.

## Rollback

1. Point `argus.nodens.dev` back at the tunnel's `404` (remove its ingress rule)
   and restart the connector. The public routes drop briefly.
2. Remove the public listener's import from the proxy config, validate, reload.
3. Revert the route and rule changes through a pull request.

The tailnet dashboard and the operator view are not touched by any of these.
