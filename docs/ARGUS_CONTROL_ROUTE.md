# Control route: threat model, plan and rollback

Decision: [D036](ARGUS_V1_DECISIONS.md). It reuses the D027 named tunnel and
the listener pattern of [ARGUS_OPERATOR_ROUTE.md](ARGUS_OPERATOR_ROUTE.md)
(D034, superseded). This document is public, so it describes controls and
failure modes in general terms only: no addresses, ports, credentials or live
weaknesses.

## What becomes reachable

`https://arguscontrol.nodens.dev`, only after two separate checks:

1. Cloudflare Access: a one-time code sent to the operator's email address.
   Nobody else is on the application's allow rule.
2. Argus sign-in: the bootstrap token plus a TOTP code, as on the tailnet.

Behind both: the full dashboard and the control API with the operations the
tailnet dashboard offers. Nothing beyond what the tailnet dashboard already
offers is added, and the tailnet path is unchanged.

Before Access passes, a visitor reaches only Cloudflare's login page. Before
the Argus sign-in passes, the dashboard loads with its controls locked, as on
the tailnet.

## Path of a request

```text
operator -> Cloudflare edge (TLS, Access login) -> named tunnel (outbound from the host)
         -> cloudflared -> unix socket -> control listener
         -> forward_auth: the API verifies the Access token, returns the operator's identity
         -> listener replaces identity headers, adds the proxy credential
         -> control API (Argus session, CSRF, origin check, operation policy)
```

## Identity

On the tailnet the listener takes the operator's login from Tailscale. That
header does not exist on this path. Instead, the API verifies the Cloudflare
Access token at the origin (signature against the team's published keys,
issuer, audience, expiry, and that the email is an enabled Argus operator) and
returns that email to the listener, which passes it on as the operator identity.
The verifier is the one D034 used, restored. Issuer, audience and key URL come
from server configuration, never from the token.

## Threats and controls

| Threat | Control |
| --- | --- |
| A stranger reaches the control API | Access refuses them at the edge. If Access were misconfigured or removed, the origin still refuses every request without a valid Access token for the configured audience: identity comes only from that token. |
| Access is bypassed by reaching the tunnel directly | The tunnel accepts traffic only from Cloudflare, and the origin verifies the token's signature regardless. |
| The operator's email account is taken over | Access passes, but every operation still needs an Argus session, which needs the bootstrap token and a current TOTP code. Failed sign-ins lock out. |
| The Cloudflare account is taken over | An attacker can change Access rules, but cannot mint tokens signed for the configured audience without also changing server config, and still faces the Argus sign-in. |
| Client forges identity headers | The listener deletes every `X-Argus-*`, `Tailscale-*` and identity header from the client, then sets identity only from the verified Access result and adds the proxy credential itself. |
| Cross-site request from another page | The API's existing CSRF tokens and Origin check apply; the allowed origins become the tailnet URL and `https://arguscontrol.nodens.dev`, nothing else. |
| Session cookie reused across hostnames | Cookies are host-only; a tailnet session does not work on this hostname or the reverse. |
| Brute force of the sign-in | Access stops unauthenticated traffic first; the existing per-identity lockout applies after. |
| Route promoted to a workload's public route | It stays out of `publicAllowlist`; the ingress check accepts the hostname only as the declared control route with its own socket. |
| Connector compromise | The connector gains one more socket. Every request on it still needs a valid Access token and an Argus session to do anything. |

Residual risks:

- The control plane is now one Cloudflare login away from the internet, not
  one tailnet away. Its safety rests on Access, the origin token check and the
  Argus sign-in together; a bug in the sign-in or session code is reachable by
  anyone who passes Access.
- Cloudflare terminates TLS and sees all traffic, including the bootstrap token
  and TOTP codes typed at sign-in.
- The API makes outbound HTTPS requests to fetch the Access signing keys.

## Plan

Each step is one PR or one operator action, verified before the next.

- [ ] 1. Accept D036; amend the hard rules in `CLAUDE.md`, `docs/PR_WORKFLOW.md`,
      the PR template, the PR guard and `docs/CLOUDFLARE.md`. Verify: the guard
      accepts the new route line and still rejects wider ones.
- [ ] 2. Build: restore the Access verifier as an identity endpoint, the control
      listener on its own socket, a second allowed origin, the exposure
      declaration, and an activation step that refuses unless the hostname
      answers with an Access refusal. Verify: verifier, listener and origin
      tests; on the server, requests straight to the socket without a valid
      token get no identity and no operation.
- [ ] 3. Operator: create the Access application for `arguscontrol.nodens.dev`
      (one-time PIN, the operator's email only) and the DNS record for the
      tunnel; put the team name and audience tag in the server's access config.
      Then enable the route. Verify: an unauthenticated probe gets the Access
      login; after login the dashboard loads locked; Argus sign-in unlocks it.

Out of scope: any hostname other than `arguscontrol.nodens.dev`; any operation
the tailnet dashboard does not offer; removing the Argus sign-in.

## Rollback

Any one of these cuts the route:

- `scripts/argus-cloudflare-activate control-route disable` removes the
  ingress rule; the hostname falls to the tunnel's 404 catch-all.
- Remove the Access application's allow rule at Cloudflare; nobody passes.
- Revert the build PR and reinstall the release; the identity endpoint and the
  listener are gone.
