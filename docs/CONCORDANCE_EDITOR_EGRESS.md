# Concordance editor login egress: threat model and rollback

Decision: [D033](ARGUS_V1_DECISIONS.md). This document is public, so it
describes controls and failure modes in general terms only: no addresses,
paths, credentials or live weaknesses. It follows the shape of
[`CONCORDANCE_PUBLIC_ROUTE.md`](CONCORDANCE_PUBLIC_ROUTE.md).

## What changes

The production `concordance-editor` control plane may open outbound DNS and
HTTPS connections, so it can complete OpenID Connect sign-in against the
Yog-Sothoth identity authority. Nothing is exposed inbound: the editor stays
tailnet-only and keeps `public` in its forbidden targets.

Nothing else gets egress: not the editor's database, object storage, publisher,
render runner or mail catcher, not its staging twin, and not the archive.

## Where the hole sits

```text
editor control plane --(identity bridge: DNS + TCP 443 only)--> cell uplink --> internet
editor control plane --(sealed bridge)--> database, object storage, publisher, runner
```

The control plane is the only container on both bridges. The sealed bridge has
own-traffic rules only and no route to the uplink.

## Threats and controls

| Threat | Control |
| --- | --- |
| Egress spreads to other editor services | Rules name only the dedicated identity bridge. The Argus Compose template attaches only the control plane to it; a render test fails if any other service joins it or if the declaration names the workload's main bridge. |
| Egress spreads to other workloads or cells | The declaration is per workload in reviewed config. The firewall renders it only for a prod-role cell and only for workloads D033 names; staging, sandbox and undeclared workloads are refused, with tests for each branch. |
| Wider ports or protocols | The allowance is fixed to DNS (to the cell's resolver only) and TCP 443. Any other entry fails validation. |
| A compromised control plane exfiltrates data over HTTPS | Residual (below). The control plane already holds the database and object-storage credentials, so a sealed bridge would not stop a compromised control plane from reading data, only from sending it out. Mitigations: the editor is tailnet-only with no public input, images are digest-pinned and promoted from staging, and egress traffic can be reviewed in connection tracking. |
| A compromised dependency in another service phones home | Those services have no route to the uplink. |
| A hostile manuscript reaches the network during render | The runner renders in-process on the sealed bridge; TeX packages come from the cache baked into the image. A missing package fails the render. |
| Dormant rule left open with nothing using it | Accepted by the operator: the rule lands before the authority exists. Until federated login is configured the control plane makes no outbound calls by design; the rule is removed by the rollback below if the federated plan is dropped. |
| Login authority spoofed | The editor checks the issuer exactly and requires an HTTPS issuer and discovery URL in production; the client secret and administrator subject are provisioned per environment on the server, never in Git. |
| Staging gains egress by promotion | Promotion copies image pins, not firewall declarations, and the staging cell refuses an egress declaration. Staging uses standalone login. |

Residual risks:

- The rule is port-scoped, not host-scoped: the control plane can reach any
  HTTPS host, not only the authority. Pinning a destination (an egress proxy or
  address allowlist) is possible later tightening, under a new review.
- Cell DNS goes through the rootless network stack's resolver, which resolves
  any public name.
- The authority itself is out of scope: it is not deployed yet and gets its own
  onboarding review.

## Rollout

1. This decision (docs only).
2. Firewall PR: the optional typed-deploy egress declaration, refusal branches,
   tests, and the `concordance-editor` declaration.
3. Editor onboarding PRs: Compose template with the two bridges, manifest,
   staging deploy in standalone login, then promotion to prod.
4. Server: plan, review the diff and apply the `personal-managed` firewall as
   in `docs/RUNBOOKS/sandbox-firewall-remediation.md`.
5. Later, once the authority is live and its issuer verified: switch prod to
   federated login in the editor's configuration.

## Rollback

- Remove the editor's egress declaration in a PR, pull, then plan and apply the
  `personal-managed` firewall. The identity bridge keeps its own-traffic rule
  only, and the editor keeps working in standalone login.
- Immediate: `--rollback` with the backup the firewall apply printed, or stop
  the editor with `argus workload stop concordance-editor`.
