"""D036: verify the Cloudflare Access token at the origin, the control route's only identity source. Every failure refuses.

Signatures are checked by the system's openssl; the standard library has no RSA.
Issuer, audience, operator and key URL come from server configuration, never from the token.
"""

from __future__ import annotations

import base64
import binascii
import http.client
import json
import math
import re
import subprocess
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any


KEY_LIFETIME_SECONDS = 3600
REFRESH_INTERVAL_SECONDS = 60
CLOCK_SKEW_SECONDS = 60
MAX_TOKEN_CHARS = 8192
MAX_KEYS_BYTES = 65536
BASE64URL = re.compile(r"^[A-Za-z0-9_-]+$")
TEAM_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
AUDIENCE_TAG = re.compile(r"^[A-Za-z0-9]{16,128}$")
RSA_ALGORITHM_ID = bytes.fromhex("300d06092a864886f70d0101010500")
OPENSSL_SLOTS = threading.BoundedSemaphore(4)


class AccessTokenError(ValueError):
    """The request carries no Access token this origin accepts."""


def _decode(part: str) -> bytes:
    if not BASE64URL.fullmatch(part):
        raise AccessTokenError("token is not base64url")
    try:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    except (binascii.Error, ValueError) as exc:
        raise AccessTokenError("token is not base64url") from exc


def _object(part: str) -> dict[str, Any]:
    try:
        value = json.loads(_decode(part))
    except (ValueError, RecursionError) as exc:  # ValueError also covers oversized integers
        raise AccessTokenError("token is not JSON") from exc
    if not isinstance(value, dict):
        raise AccessTokenError("token is not a JSON object")
    return value


def _der(tag: int, body: bytes) -> bytes:
    length = len(body)
    if length < 128:
        return bytes([tag, length]) + body
    encoded = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([tag, 0x80 | len(encoded)]) + encoded + body


def _der_integer(value: bytes) -> bytes:
    value = value.lstrip(b"\0") or b"\0"
    return _der(0x02, b"\0" + value if value[0] & 0x80 else value)


def public_key_pem(jwk: Mapping[str, Any]) -> bytes:
    """Encode an RSA JWK as the SubjectPublicKeyInfo PEM openssl reads."""
    key = _der(0x30, _der_integer(_decode(jwk["n"])) + _der_integer(_decode(jwk["e"])))
    info = _der(0x30, RSA_ALGORITHM_ID + _der(0x03, b"\0" + key))
    body = base64.encodebytes(info)
    return b"-----BEGIN PUBLIC KEY-----\n" + body + b"-----END PUBLIC KEY-----\n"


def _signature_valid(pem: bytes, signed: bytes, signature: bytes) -> bool:
    # The key id is public, so bound how many openssl processes junk signatures can start.
    if not OPENSSL_SLOTS.acquire(timeout=5):
        raise AccessTokenError("signature check is busy")
    try:
        with tempfile.NamedTemporaryFile() as key_file, tempfile.NamedTemporaryFile() as signature_file:
            key_file.write(pem)
            key_file.flush()
            signature_file.write(signature)
            signature_file.flush()
            result = subprocess.run(
                ["openssl", "dgst", "-sha256", "-verify", key_file.name, "-signature", signature_file.name],
                input=signed,
                capture_output=True,
                timeout=5,
                check=False,
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AccessTokenError("signature check unavailable") from exc
    finally:
        OPENSSL_SLOTS.release()
    return result.returncode == 0


def fetch_keys(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=5) as response:  # noqa: S310 - https URL built from validated config
        return response.read(MAX_KEYS_BYTES + 1)


class Verifier:
    def __init__(
        self,
        issuer: str,
        audience: str,
        operator: str,
        *,
        fetch: Callable[[str], bytes] = fetch_keys,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.issuer = issuer
        self.audience = audience
        self.operator = operator
        self._fetch = fetch
        self._clock = clock
        self._now = now
        self._keys: dict[str, bytes] = {}
        self._fetched_at: float | None = None
        self._attempted_at: float | None = None
        self._lock = threading.Lock()

    def _key(self, kid: str) -> bytes:
        with self._lock:
            current = self._clock()
            fresh = self._fetched_at is not None and current - self._fetched_at < KEY_LIFETIME_SECONDS
            if fresh and kid in self._keys:
                return self._keys[kid]
            if self._attempted_at is None or current - self._attempted_at >= REFRESH_INTERVAL_SECONDS:
                self._attempted_at = current
                self._keys = self._load()
                self._fetched_at = current
                fresh = True
            if not fresh or kid not in self._keys:
                raise AccessTokenError("no current signing key for this token")
            return self._keys[kid]

    def _load(self) -> dict[str, bytes]:
        try:
            raw = self._fetch(f"{self.issuer}/cdn-cgi/access/certs")
            if len(raw) > MAX_KEYS_BYTES:
                raise AccessTokenError("signing keys response is too large")
            return {
                str(item["kid"]): public_key_pem(item)
                for item in json.loads(raw)["keys"]
                if item.get("kty") == "RSA"
            }
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise AccessTokenError("signing keys unavailable") from exc

    def verify(self, token: str) -> str:
        """Return the operator email, or raise AccessTokenError."""
        parts = token.split(".")
        if len(token) > MAX_TOKEN_CHARS or len(parts) != 3:
            raise AccessTokenError("token is missing or malformed")
        header = _object(parts[0])
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str) or "crit" in header:
            raise AccessTokenError("token algorithm or key id is not accepted")
        signature = _decode(parts[2])
        if not _signature_valid(self._key(header["kid"]), f"{parts[0]}.{parts[1]}".encode(), signature):
            raise AccessTokenError("token signature is invalid")
        claims = _object(parts[1])
        now = self._now()
        audience = claims.get("aud")
        expires = claims.get("exp")
        not_before = claims.get("nbf", 0)
        email = claims.get("email")
        if claims.get("iss") != self.issuer:
            raise AccessTokenError("token issuer is wrong")
        if self.audience not in (audience if isinstance(audience, list) else [audience]):
            raise AccessTokenError("token audience is wrong")
        if not isinstance(expires, (int, float)) or not math.isfinite(expires) or expires <= now:
            raise AccessTokenError("token is expired")
        if not isinstance(not_before, (int, float)) or not_before > now + CLOCK_SKEW_SECONDS:
            raise AccessTokenError("token is not valid yet")
        if not isinstance(email, str) or email.strip().lower() != self.operator:
            raise AccessTokenError("token identity is not the configured operator")
        return self.operator


def from_environment(environment: Mapping[str, str], **options: Any) -> Verifier | None:
    """A Verifier from server config; None (check disabled, so refuse) when incomplete or unsafe."""
    team = environment.get("ARGUS_ACCESS_TEAM", "").strip()
    audience = environment.get("ARGUS_ACCESS_AUD", "").strip()
    operator = environment.get("ARGUS_ACCESS_OPERATOR", "").strip().lower()
    if not TEAM_NAME.match(team) or not AUDIENCE_TAG.match(audience) or "@" not in operator:
        return None
    return Verifier(f"https://{team}.cloudflareaccess.com", audience, operator, **options)
