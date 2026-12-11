"""D034: the read-only operator listener refuses everything but a verified GET/HEAD."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def load_plan():
    loader = importlib.machinery.SourceFileLoader("argus_caddy_plan", str(ROOT / "scripts" / "argus-caddy-dashboard-plan"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


ROUTES = {"dashboard": {"port": 8088, "bind": "tailscale"}, "api": {"bind": "127.0.0.1", "port": 8099, "public": False}}


class OperatorListenerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.plan = load_plan()
        self.caddy = self.plan.render_operator(ROUTES)

    def test_the_listener_is_exactly_the_reviewed_one(self) -> None:
        # Exact on purpose: a directive added outside `route` runs before it and skips the token check.
        directives = [line.strip() for line in self.caddy.splitlines() if line.strip() and not line.startswith("#")]
        self.assertEqual(
            [
                "http://argus.nodens.dev {",
                "bind unix//var/lib/argus/operator-ingress/dashboard.sock|0660",
                "root * /srv/argus/control-plane/dashboard/public",
                "header Cache-Control no-store",
                "route {",
                "@write not method GET HEAD",
                "respond @write 405",
                "request_header -X-Argus-*",
                "request_header -Tailscale-*",
                "request_header -Cookie",
                "forward_auth 127.0.0.1:8099 {",
                "uri /api/access/verify",
                "}",
                "@state path /api/dashboard-state /api/metrics",
                "reverse_proxy @state 127.0.0.1:8099",
                "respond /api/* 404",
                "file_server",
                "}",
                "}",
            ],
            directives,
        )

    def test_the_tailnet_route_is_unchanged_by_it(self) -> None:
        tailnet = self.plan.render(ROUTES)
        self.assertNotIn("argus.nodens.dev", tailnet)
        self.assertNotIn("forward_auth", tailnet)

    def test_the_dashboard_goes_view_only_on_that_hostname(self) -> None:
        source = (ROOT / "control-plane" / "dashboard" / "generate_dashboard.py").read_text()
        self.assertIn('["argus.nodens.dev", "ops.nodens.dev"].includes(location.hostname)', source)
        style = (ROOT / "control-plane" / "dashboard" / "m5_style.py").read_text()
        self.assertIn("[data-read-only] .session-control", style)
        # D035: stage controls are hidden too, and the public copy names no address or path.
        self.assertIn("[data-read-only] [data-stage-action]", style)
        self.assertIn('state?.publicView ? "Private (tailnet only)"', source)


if __name__ == "__main__":
    unittest.main()
