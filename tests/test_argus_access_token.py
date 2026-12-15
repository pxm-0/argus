"""D036: the origin verifies the Cloudflare Access token itself, fails closed, and is the control route's only identity."""

from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import argus_access_token as access  # noqa: E402
from tests.test_argus_operation_api import load_server  # noqa: E402

EMAIL = "owner@example.invalid"
TEAM = "example-team"
ISSUER = f"https://{TEAM}.cloudflareaccess.com"
AUDIENCE = "a" * 64
NOW = 1_700_000_000
ENV = {"ARGUS_ACCESS_TEAM": TEAM, "ARGUS_ACCESS_AUD": AUDIENCE, "ARGUS_ACCESS_OPERATOR": EMAIL}


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Signer:
    def __init__(self, directory: Path, name: str) -> None:
        self.path = directory / f"{name}.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(self.path), "2048"], check=True, capture_output=True)
        modulus = subprocess.run(
            ["openssl", "rsa", "-in", str(self.path), "-noout", "-modulus"], check=True, capture_output=True, text=True
        ).stdout.strip().split("=", 1)[1]
        self.jwk = {"kid": name, "kty": "RSA", "n": b64(bytes.fromhex(modulus)), "e": b64((65537).to_bytes(3, "big"))}

    def token(self, *, header: dict | None = None, **claims: object) -> str:
        head = {"alg": "RS256", "kid": self.jwk["kid"], **(header or {})}
        body = {"iss": ISSUER, "aud": [AUDIENCE], "exp": NOW + 600, "email": EMAIL, **claims}
        signing_input = f"{b64(json.dumps(head).encode())}.{b64(json.dumps(body).encode())}"
        signature = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(self.path)],
            input=signing_input.encode(), check=True, capture_output=True,
        ).stdout
        return f"{signing_input}.{b64(signature)}"


class VerifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.signer = Signer(Path(cls.directory.name), "current")
        cls.stranger = Signer(Path(cls.directory.name), "stranger")

    def setUp(self) -> None:
        self.fetches: list[str] = []
        self.published = [self.signer.jwk]
        self.monotonic = [0.0]
        self.verifier = access.from_environment(ENV, fetch=self.fetch, clock=lambda: self.monotonic[0], now=lambda: NOW)

    def fetch(self, url: str) -> bytes:
        self.fetches.append(url)
        if self.published is None:
            raise OSError("unreachable")
        return json.dumps({"keys": self.published}).encode()

    def refused(self, token: str) -> None:
        with self.assertRaises(access.AccessTokenError):
            self.verifier.verify(token)

    def test_a_valid_token_returns_the_operator_and_fetches_the_configured_keys(self) -> None:
        self.assertEqual(EMAIL, self.verifier.verify(self.signer.token()))
        self.assertEqual([f"{ISSUER}/cdn-cgi/access/certs"], self.fetches)

    def test_missing_or_malformed_tokens_are_refused(self) -> None:
        huge_integer = b64(b'{"a":' + b"9" * 5000 + b"}") + ".a.b"
        oversized_but_signed = self.signer.token(pad="x" * access.MAX_TOKEN_CHARS)
        for token in ("", "a.b", "a.b.c", "!!.!!.!!", huge_integer, oversized_but_signed):
            with self.subTest(token=token[:10]):
                self.refused(token)

    def test_a_signature_from_another_key_is_refused(self) -> None:
        self.refused(self.stranger.token(header={"kid": "current"}))

    def test_a_tampered_payload_is_refused(self) -> None:
        head, _, signature = self.signer.token().split(".")
        forged = b64(json.dumps({"iss": ISSUER, "aud": [AUDIENCE], "exp": NOW + 9999, "email": EMAIL}).encode())
        self.refused(f"{head}.{forged}.{signature}")

    def test_only_rs256_is_accepted(self) -> None:
        for algorithm in ("none", "HS256", "RS512"):
            with self.subTest(algorithm=algorithm):
                self.refused(self.signer.token(header={"alg": algorithm}))

    def test_wrong_claims_are_refused(self) -> None:
        for claims in (
            {"aud": ["b" * 64]},
            {"aud": []},
            {"iss": "https://other.cloudflareaccess.com"},
            {"exp": NOW - 1},
            {"exp": "never"},
            {"exp": float("inf")},
            {"nbf": NOW + 3600},
            {"email": "someone@example.invalid"},
            {"email": None},
        ):
            with self.subTest(claims=claims):
                self.refused(self.signer.token(**claims))

    def test_unreachable_signing_keys_refuse_and_are_not_hammered(self) -> None:
        self.published = None
        self.refused(self.signer.token())
        self.refused(self.signer.token())
        self.assertEqual(1, len(self.fetches))

    def test_a_rotated_key_is_picked_up_after_the_refresh_interval(self) -> None:
        self.published = [self.stranger.jwk]
        self.refused(self.signer.token())
        self.published = [self.signer.jwk]
        self.monotonic[0] = access.REFRESH_INTERVAL_SECONDS
        self.assertEqual(EMAIL, self.verifier.verify(self.signer.token()))

    def test_cached_keys_expire(self) -> None:
        self.verifier.verify(self.signer.token())
        self.published = None
        self.monotonic[0] = access.KEY_LIFETIME_SECONDS
        self.refused(self.signer.token())

    def test_incomplete_or_unsafe_configuration_disables_the_check(self) -> None:
        for override in (
            {"ARGUS_ACCESS_TEAM": ""},
            {"ARGUS_ACCESS_TEAM": "evil.example.com/x"},
            {"ARGUS_ACCESS_AUD": ""},
            {"ARGUS_ACCESS_OPERATOR": ""},
        ):
            with self.subTest(override=override):
                self.assertIsNone(access.from_environment({**ENV, **override}))


class Verified:
    def verify(self, token: str) -> str:
        if token != "good":
            raise access.AccessTokenError("bad token")
        return EMAIL


class EndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.server = load_server(Path(self.directory.name))

    def status(self, token: str, *, verifier: object, enabled: bool = True, peer: str = "127.0.0.1") -> int:
        return self.identity(token, verifier=verifier, enabled=enabled, peer=peer)[0]

    def identity(self, token: str, *, verifier: object, enabled: bool = True, peer: str = "127.0.0.1") -> tuple[int, dict]:
        handler = object.__new__(self.server.Handler)
        handler.path = "/api/access/identity"
        handler.headers = {"Cf-Access-Jwt-Assertion": token}
        handler.client_address = (peer, 1)
        sent: list[tuple[int, dict]] = []
        handler.send_json = lambda status, payload, headers=None: sent.append((status, dict(headers or {})))
        operator = {"identity": EMAIL, "role": "owner"} if enabled else None
        with (
            patch.object(self.server, "ACCESS", verifier),
            patch.object(self.server, "enabled_operator", return_value=operator),
            redirect_stdout(io.StringIO()),
        ):
            handler.handle_get()
        return sent[0]

    def test_only_a_verified_enabled_owner_from_loopback_passes(self) -> None:
        self.assertEqual(200, self.status("good", verifier=Verified()))
        self.assertEqual(403, self.status("bad", verifier=Verified()))
        self.assertEqual(403, self.status("good", verifier=Verified(), enabled=False))
        self.assertEqual(403, self.status("good", verifier=Verified(), peer="192.0.2.1"))
        self.assertEqual(403, self.status("good", verifier=None))

    def test_only_a_pass_carries_the_verified_identity(self) -> None:
        self.assertEqual((200, {"X-Argus-Access-Login": EMAIL}), self.identity("good", verifier=Verified()))
        self.assertEqual({}, self.identity("bad", verifier=Verified())[1])

    def origin_ok(self, origin: str, verifier: object) -> bool:
        handler = object.__new__(self.server.Handler)
        handler.headers = {"Origin": origin}
        with patch.object(self.server, "ACCESS", verifier), patch.object(self.server, "operator_origin", return_value="https://tailnet.example"):
            return handler.origin_valid()

    def test_the_control_origin_is_allowed_only_once_access_is_configured(self) -> None:
        self.assertTrue(self.origin_ok("https://tailnet.example", None))
        self.assertTrue(self.origin_ok("https://tailnet.example", Verified()))
        self.assertTrue(self.origin_ok("https://arguscontrol.nodens.dev", Verified()))
        self.assertFalse(self.origin_ok("https://arguscontrol.nodens.dev", None))
        for origin in ("https://argus.nodens.dev", "http://arguscontrol.nodens.dev", "https://arguscontrol.nodens.dev.evil", "", "null"):
            with self.subTest(origin=origin):
                self.assertFalse(self.origin_ok(origin, Verified()))


if __name__ == "__main__":
    unittest.main()
