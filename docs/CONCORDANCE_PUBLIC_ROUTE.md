# Concordance public route: threat model and rollback

Decision: [D032](ARGUS_V1_DECISIONS.md) (proposed). This document is public, so it
describes controls and failure modes in general terms only: no addresses, ports,
paths, credentials or live weaknesses. It follows the shape of
[`NODENS_PUBLIC_ROUTE.md`](NODENS_PUBLIC_ROUTE.md) and reuses the D027 mechanism.

## What becomes public

- `https://concordance.nodens.dev`: the `concordance-archive` workload, a web
  server that serves only published, prebuilt releases read-only.

Nothing else. `concordance-editor` (the control plane, publisher, render runner,
database and object storage), the Argus dashboard, the control API, every other
workload and the host stay reachable only on the tailnet.

## How it differs from D027

`nodens-production` is a static site built from Git. The Concordance archive is
also static at request time, but its content is written by another workload: the
private editor's publisher produces each release and switches the archive's
`current` release atomically. The public surface is therefore only as safe as
what the publisher is allowed to hand over. The controls below put a reviewed,
one-way boundary between the two.

## Path of a request

```text
visitor -> Cloudflare edge (TLS, optional Access) -> named tunnel (outbound from the host)
        -> cloudflared on the host -> concordance-archive's private ingress -> static release files
```

No inbound port is opened on the host or the router. The archive has no network
path to the editor, its database or its object storage.

## Threats and controls

| Threat | Control |
| --- | --- |
| Over-exposure: the editor, another workload or the host becomes reachable through the tunnel | The D027 allowlist gains exactly one entry (`concordance-archive`, `concordance.nodens.dev`). The tunnel ingress names only allowlisted hostnames and ends in the `http_status:404` catch-all. Policy, doctor, reconcile and smoke fail on any other workload or hostname, with tests for the allowed and denied branch. `concordance-editor` keeps `public` in its forbidden targets. |
| Editor routes leak through the archive | The archive's server config answers 404 for the editor's route prefixes (admin, API, login, review, framework internals) and serves only files under the current release with `try_files ... =404`. A smoke probe asserts 404 on each of those prefixes through the public hostname. |
| A draft, unreviewed or private file is published | Only the publisher writes releases, and only after the editor's review flow approves a release. Releases are written to a staging directory and switched in by an atomic symlink change, so a partial release is never served. The archive mounts the release tree read-only. Before the public stage, a release inventory check confirms that the published tree contains only the expected public file types and no source maps, environment files or storage keys. |
| A compromised editor publishes hostile content | Releases are static files served with a strict Content-Security-Policy (`default-src 'self'`, no inline script, `frame-ancestors 'none'`), `nosniff` and `X-Frame-Options DENY`. The archive executes nothing. Rollback (below) stops public traffic without needing the editor. |
| Archive compromise reaches the editor or the estate | The archive container is read-only, drops all capabilities, has no secrets and, in the Argus Compose template, sits only on its own internal bridge (Concordance's own production Compose file puts it on a separate but egress-capable network; the template must make it internal). It has no route to the editor's networks, database or object storage, and the connector can reach only the archive's ingress. |
| Tunnel credential theft | As D027: credentials stay on the server only, root-owned and readable only by the connector's group, never in Git or chat. On suspected exposure, delete and recreate the tunnel and update the DNS route. |
| Origin attacked directly, bypassing Cloudflare | No inbound listener; the origin is reachable only through the tunnel or the tailnet. |
| Abuse or volumetric load | Static responses through Cloudflare's cache and DDoS protection. The public workload has no write endpoints, forms or accounts. |
| Wrong build published | Archive and editor images are digest-pinned in Git and promoted only after a succeeded staging deploy of the same digest, as for every Argus workload. |
| Silent outage | A public health probe of the archive runs next to the tailnet probe and feeds the existing alerting. |
| Staged rollout skipped | As D027: the protected stage (401/403 without an Access session, 200 with one) must be recorded before `cloudflare-public` can be applied. |

Residual risks:
- The archive is only as safe as the publisher's release gate. A change that lets
  the archive run code, accept input or read from the editor at request time
  needs a new review under D032 or a successor decision.
- The editor's identity provider and secrets are out of scope here; they stay
  tailnet-only and are reviewed when the editor is onboarded for deploy. That
  review must also cover the render runner, which drives a container daemon to
  build releases.
- Cloudflare is a trusted third party for TLS and request handling.

## Prerequisites (not part of this decision)

These land in their own PRs before the protected stage:

1. Digest-pinned images for the archive and editor (`argus release import|pin`).
2. Reviewed Compose templates and manifest operations for both workloads, tailnet-only.
3. Server-side secrets for the editor, provisioned by the operator on the server.
4. A tailnet deploy of both workloads with green health, smoke and backup evidence.

## Rollout stages

1. **Prepared:** the allowlist knows `concordance-archive` at `concordance.nodens.dev`, the hostname is not yet routed, and all checks are green.
2. **Protected:** the tunnel ingress gains the hostname behind Cloudflare Access limited to the operator. The route-prefix 404 probes, release inventory check and protected-stage probes are recorded as activation evidence.
3. **Public:** a reviewed PR raises the archive's desired access to `cloudflare-public` (D028). Then the Access application is removed and the probe answers 200 without authentication.

## Rollback

From any stage, in order. Each step alone stops public traffic:

1. Remove the `concordance.nodens.dev` ingress rule (the nodens rules and the catch-all stay), validate, and reload the connector.
2. `argus-cloudflare-rollback` lowers the archive's server effective access to `tailnet` and records an audit event. The reviewed desired state changes only through a pull request (step 4).
3. Optionally remove the proxied DNS record at Cloudflare.
4. Remove the allowlist entry and revert the access and route changes through a pull request.

The nodens route and the archive's tailnet route are untouched at every stage.
