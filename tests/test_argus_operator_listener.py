"""D035: the public listener serves only the status page and /api/public-status, GET/HEAD only."""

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
        # Exact on purpose: D035 allows only the status directory and one API path on this socket.
        directives = [line.strip() for line in self.caddy.splitlines() if line.strip() and not line.startswith("#")]
        self.assertEqual(
            [
                "http://argus.nodens.dev {",
                "bind unix//var/lib/argus/operator-ingress/dashboard.sock|0660",
                "root * /srv/argus/control-plane/status-page",
                "header {",
                "Cache-Control no-store",
                "Content-Security-Policy \"default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; img-src data:; "
                "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'\"",
                "X-Content-Type-Options nosniff",
                "Referrer-Policy no-referrer",
                "}",
                "route {",
                "@write not method GET HEAD",
                "respond @write 405",
                "request_header -X-Argus-*",
                "request_header -Tailscale-*",
                "request_header -Cookie",
                "request_header -Cf-Access-Jwt-Assertion",
                "@status path /api/public-status",
                "reverse_proxy @status 127.0.0.1:8099",
                "respond /api/* 404",
                "file_server",
                "}",
                "}",
            ],
            directives,
        )

    def test_the_status_directory_holds_only_the_page(self) -> None:
        directory = ROOT / "control-plane" / "status-page"
        self.assertEqual({"index.html", "status.js"}, {path.name for path in directory.iterdir()})

    def test_the_page_reads_only_the_public_status(self) -> None:
        script = (ROOT / "control-plane" / "status-page" / "status.js").read_text()
        page = (ROOT / "control-plane" / "status-page" / "index.html").read_text()
        self.assertIn('fetch("/api/public-status"', script)
        self.assertEqual(1, script.count("fetch("))
        self.assertNotIn("innerHTML", script)
        for forbidden in ("/api/dashboard-state", "/api/metrics", "/api/session", "<form", "<input"):
            self.assertNotIn(forbidden, script + page)

    def test_the_tailnet_route_is_unchanged_by_it(self) -> None:
        tailnet = self.plan.render(ROUTES)
        self.assertNotIn("argus.nodens.dev", tailnet)
        self.assertNotIn("status-page", tailnet)

    def test_the_tailnet_route_never_reaches_the_access_identity_check(self) -> None:
        # D036 review: tailnet callers could otherwise tie up the verifier the control route depends on.
        tailnet = self.plan.render(ROUTES)
        self.assertLess(tailnet.index("respond /api/access/identity 404"), tailnet.index("reverse_proxy"))

    def test_the_dashboard_no_longer_has_a_view_only_mode(self) -> None:
        source = (ROOT / "control-plane" / "dashboard" / "generate_dashboard.py").read_text()
        self.assertNotIn("argus.nodens.dev", source)


if __name__ == "__main__":
    unittest.main()
