from __future__ import annotations

import os
import subprocess
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class RemediationWorkflowTests(unittest.TestCase):
    def run_guard(self, body: str, *, base: str = "main") -> subprocess.CompletedProcess[str]:
        workflow = (ROOT / ".github" / "workflows" / "p0-pr-guard.yml").read_text()
        embedded = workflow.split("python3 - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
        environment = os.environ.copy()
        environment.update({"PR_BASE": base, "PR_BODY": body})
        return subprocess.run(
            ["python3", "-c", textwrap.dedent(embedded)],
            text=True,
            capture_output=True,
            check=False,
            env=environment,
        )

    def valid_body(self) -> str:
        return """## P0 Scope
## Verification
## Safety Checklist
- [x] This PR is phase-scoped
- [x] No secrets
- [x] No Tailscale Funnel was enabled.
- [x] No Cloudflare tunnel was started or enabled.
- [x] No DNS records were created.
- [x] No router ports were opened.
- [x] No public route was exposed.
Acceptance summaries
- [x] Acceptance summary N/A (docs-only or no server evidence required); reason documented in Notes.
## Notes
- Local-only code and documentation; no server evidence required.
"""

    def test_p0_guard_requires_remediation_branches_to_target_main(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "p0-pr-guard.yml").read_text()
        self.assertIn("github.base_ref", workflow)
        self.assertIn('if base != "main"', workflow)
        self.assertNotIn("head.startswith", workflow)
        self.assertIn("remediation PRs must target main", workflow)
        self.assertIn('"Acceptance summaries"', workflow)
        self.assertIn("Acceptance summary attached above", workflow)
        self.assertIn("Acceptance summary N/A", workflow)
        self.assertEqual(0, self.run_guard(self.valid_body()).returncode)
        self.assertNotEqual(0, self.run_guard(self.valid_body(), base="argus").returncode)
        for wave2_base in ("integration/wave2", "fix/installer-bugs-wave2"):
            self.assertEqual(0, self.run_guard(self.valid_body(), base=wave2_base).returncode, wave2_base)

        attached_without_digests = self.valid_body().replace(
            "- [x] Acceptance summary N/A (docs-only or no server evidence required); reason documented in Notes.",
            "- [x] Acceptance summary attached above.",
        )
        self.assertNotEqual(0, self.run_guard(attached_without_digests).returncode)
        no_disposition = self.run_guard(self.valid_body().replace("- [x] Acceptance summary N/A", "- [ ] Acceptance summary N/A"))
        self.assertNotEqual(0, no_disposition.returncode)
        self.assertIn("- [x] Acceptance summary attached above.", no_disposition.stdout)
        self.assertIn("reason documented in Notes.", no_disposition.stdout)
        fake_digests = attached_without_digests.replace(
            "Acceptance summaries",
            "Acceptance summaries\nsha256:x sha256:y",
        )
        self.assertNotEqual(0, self.run_guard(fake_digests).returncode)
        valid_row = (
            "| cross-project-reachability | baseline | oreochiserver | 3/3 | fail | "
            "`sha256:" + "a" * 64 + "` | `sha256:" + "b" * 64 + "` |"
        )
        attached = attached_without_digests.replace("Acceptance summaries", "Acceptance summaries\n" + valid_row)
        self.assertEqual(0, self.run_guard(attached).returncode)

    APPROVED_ROUTE = (
        "- [x] Approved public route under D027: nodens-production at nodens.dev and www.nodens.dev "
        "through a named Cloudflare tunnel; no other workload, hostname or tunnel."
    )
    EXPOSURE_BOXES = (
        "- [x] No Cloudflare tunnel was started or enabled.\n",
        "- [x] No DNS records were created.\n",
        "- [x] No public route was exposed.\n",
    )

    def without_exposure_boxes(self) -> str:
        body = self.valid_body()
        for box in self.EXPOSURE_BOXES:
            body = body.replace(box, "")
        return body

    def test_guard_accepts_only_the_d027_route_in_place_of_the_exposure_boxes(self) -> None:
        # D027 authorizes exactly one public route; Funnel and router ports stay banned for every PR.
        self.assertNotEqual(0, self.run_guard(self.without_exposure_boxes()).returncode)
        approved = self.without_exposure_boxes().replace("- [x] No router ports", self.APPROVED_ROUTE + "\n- [x] No router ports")
        self.assertEqual(0, self.run_guard(approved).returncode, self.run_guard(approved).stdout)
        widened = approved.replace("nodens.dev and www.nodens.dev", "nodens.dev, www.nodens.dev and staging.nodens.dev")
        self.assertNotEqual(0, self.run_guard(widened).returncode)
        for still_required in ("- [x] No Tailscale Funnel was enabled.\n", "- [x] No router ports were opened.\n"):
            self.assertNotEqual(0, self.run_guard(approved.replace(still_required, "")).returncode, still_required)

    D032_ROUTE = (
        "- [x] Approved public route under D032: concordance-archive at concordance.nodens.dev "
        "through the D027 named Cloudflare tunnel; no other workload, hostname or tunnel."
    )

    def test_guard_accepts_the_d032_route_only_verbatim(self) -> None:
        approved = self.without_exposure_boxes().replace("- [x] No router ports", self.D032_ROUTE + "\n- [x] No router ports")
        self.assertEqual(0, self.run_guard(approved).returncode, self.run_guard(approved).stdout)
        for wider in ("concordance-editor at concordance.nodens.dev", "concordance-archive at concordance.nodens.dev and editor.nodens.dev"):
            body = approved.replace("concordance-archive at concordance.nodens.dev", wider)
            self.assertNotEqual(0, self.run_guard(body).returncode, wider)
        self.assertNotEqual(0, self.run_guard(approved.replace("- [x] No Tailscale Funnel was enabled.\n", "")).returncode)

    D035_ROUTE = (
        "- [x] Approved public status route under D035: sanitized Argus status page at argus.nodens.dev "
        "through the D027 named Cloudflare tunnel; read-only, no sign-in, no operations; no other hostname or tunnel."
    )

    def test_guard_accepts_the_d035_status_route_only_verbatim(self) -> None:
        approved = self.without_exposure_boxes().replace("- [x] No router ports", self.D035_ROUTE + "\n- [x] No router ports")
        self.assertEqual(0, self.run_guard(approved).returncode, self.run_guard(approved).stdout)
        superseded = approved.replace(self.D035_ROUTE, "- [x] Approved operator route under D034: read-only Argus dashboard at argus.nodens.dev behind "
            "Cloudflare Access through the D027 named Cloudflare tunnel; never public; no other hostname or tunnel.")
        self.assertNotEqual(0, self.run_guard(superseded).returncode, "D034 line still accepted")
        for old, wider in (("sanitized Argus status page", "Argus dashboard"), ("no sign-in, no operations", "with sign-in")):
            self.assertNotEqual(0, self.run_guard(approved.replace(old, wider)).returncode, wider)
        self.assertNotEqual(0, self.run_guard(approved.replace("- [x] No router ports were opened.\n", "")).returncode)

    def test_guard_accepts_the_d036_control_route_only_verbatim(self) -> None:
        line = ("- [x] Approved control route under D036: Argus control panel at arguscontrol.nodens.dev behind "
                "Cloudflare Access and Argus sign-in through the D027 named Cloudflare tunnel; no other hostname or tunnel.")
        approved = self.without_exposure_boxes().replace("- [x] No router ports", line + "\n- [x] No router ports")
        self.assertEqual(0, self.run_guard(approved).returncode, self.run_guard(approved).stdout)
        for old, wider in (("behind Cloudflare Access and Argus sign-in", "behind Argus sign-in"),
                           ("arguscontrol.nodens.dev", "*.nodens.dev"), ("no other hostname or tunnel.", "")):
            self.assertNotEqual(0, self.run_guard(approved.replace(old, wider)).returncode, wider)

    def test_current_documentation_has_distinct_paths(self) -> None:
        index = (ROOT / "docs" / "README.md").read_text()
        for heading in ("## Operator", "## Contributor", "## Architecture", "## Historical Record"):
            self.assertIn(heading, index)
        operations = (ROOT / "docs" / "OPERATIONS.md").read_text()
        self.assertIn("argus dashboard url", operations)
        self.assertIn("argus workload show <id>", operations)
        self.assertIn("argus workload move preview <id>", operations)
        self.assertNotIn("scripts/argus-open intake-os --mode tailnet", operations)
        self.assertNotIn("http://<tailscale-ip>:8088", operations)


if __name__ == "__main__":
    unittest.main()
