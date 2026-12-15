# Argus Agent Notes

This repository is the P0 handoff and source of truth for Argus work.

## Hard Rules

- Land every P0 plan, phase, and task through a pull request.
- Do not commit phase work directly to `main`.
- Do not expose services publicly by default. The only exceptions are the route authorized by D027 (`nodens-production` at `nodens.dev` and `www.nodens.dev` through a named tunnel; see `docs/NODENS_PUBLIC_ROUTE.md`) and the route authorized by D032 (`concordance-archive` at `concordance.nodens.dev` through the same tunnel; see `docs/CONCORDANCE_PUBLIC_ROUTE.md`).
- D035 (superseding D034) allows one more public page: a sanitized, read-only Argus status page at `argus.nodens.dev`, through the same tunnel and with no login (see `docs/ARGUS_PUBLIC_STATUS.md`). It shows only the fields D035 lists. The dashboard, the control API's operations and sign-in stay off it.
- D036 allows the full Argus control panel at `arguscontrol.nodens.dev`, through the same tunnel, only behind Cloudflare Access and the Argus sign-in together (see `docs/ARGUS_CONTROL_ROUTE.md`).
- Do not enable Tailscale Funnel.
- Do not start Cloudflare tunnels or create DNS records, except for the D027, D032, D035 and D036 routes.
- Never use Cloudflare Quick Tunnels.
- Do not open router ports.
- Do not commit secrets, tokens, `.env`, runtime files, workload source, or backups.
- Use `oreochiserver` evidence for server-required tasks.

## Skill Routing

When the user's request matches an available gstack skill, invoke it.

- Product and scope shaping -> `/office-hours` or `/spec`
- Plan review -> `/plan-ceo-review`, `/plan-eng-review`, `/plan-design-review`, or `/autoplan`
- Implementation debugging -> `/investigate`
- QA and smoke testing -> `/qa` or `/qa-only`
- Code review and diff checks -> `/review`
- PR creation and phase shipping -> `/ship`
- Post-ship docs -> `/document-release`
- Save or restore context -> `/context-save` or `/context-restore`

## P0 Workflow

- Follow `docs/PR_WORKFLOW.md`.
- Work one GitHub issue at a time when possible.
- Keep all other Cloudflare work plan-only; widening D027, D032, D035 or D036 needs a new decision, threat model and PR.
- Treat the PR template as a required safety gate, not a formality.

## Identity (learned from session audit)
- GitHub: pushes as **pxm-0** (pinned via ~/.gitconfig — don't switch accounts manually).
