"""Web Push from first principles: RFC 8291 encryption, RFC 8292 VAPID, one POST.

Everything a push service is told goes through here. The endpoint was handed to us by a
browser, so it is matched against the known push services before every request as well as
when it is stored, and a redirect is never followed.

Errors name what was wrong and never the value: both the endpoint's path and the keys are
enough to push to somebody's phone.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol
from urllib.error import HTTPError

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from airhead.repo.reminders import PushSubscription

TIMEOUT_SECONDS = 10.0
MESSAGE_TTL_SECONDS = 43_200
TOKEN_LIFETIME = timedelta(hours=12)

POINT_BYTES = 65
AUTH_BYTES = 16
_SALT_BYTES = 16
_RECORD_SIZE = 4096
# One record has to hold everything: 16 bytes of tag and the delimiter come off the top,
# and a push service need not accept a body (with its 86-byte header) over 4096 bytes.
MAX_PLAINTEXT = _RECORD_SIZE - 86 - 16 - 1

# --- where a push may go --------------------------------------------------------------

MAX_ENDPOINT = 2048
_HOSTS = frozenset(
    {"web.push.apple.com", "fcm.googleapis.com", "updates.push.services.mozilla.com"}
)
_HOST_SUFFIXES = (".push.apple.com", ".notify.windows.com")
# Matched as a whole instead of parsed: a URL parser that is lenient here and strict in
# `urllib` is how an allow-list gets talked around. A port, userinfo, an escaped or
# non-ASCII host, whitespace and a fragment all have no way to match.
_ENDPOINT = re.compile(
    r"https://(?P<host>[a-z0-9-]+(?:\.[a-z0-9-]+)+)/[A-Za-z0-9._~:/?@!$&'()*+,;=%-]*"
)


def endpoint_host(endpoint: str) -> str | None:
    """The host of an endpoint we may post to, or None for any other address."""
    match = _ENDPOINT.fullmatch(endpoint) if len(endpoint) <= MAX_ENDPOINT else None
    if match is None:
        return None
    host = match["host"]
    return host if host in _HOSTS or host.endswith(_HOST_SUFFIXES) else None


# --- keys -----------------------------------------------------------------------------

_BASE64URL = re.compile(r"[A-Za-z0-9_-]*")


def b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def b64url_decode(text: str) -> bytes:
    """Strict: the standard decoder skips characters it does not know."""
    bare = text.rstrip("=")
    if not _BASE64URL.fullmatch(bare):
        raise ValueError("not base64url")
    try:
        return base64.urlsafe_b64decode(bare + "=" * (-len(bare) % 4))
    except binascii.Error:
        raise ValueError("not base64url") from None


def load_public_key(text: str) -> ec.EllipticCurvePublicKey:
    raw = b64url_decode(text)
    if len(raw) != POINT_BYTES or raw[0] != 0x04:
        raise ValueError("not an uncompressed P-256 point")
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)


def load_auth_secret(text: str) -> bytes:
    raw = b64url_decode(text)
    if len(raw) != AUTH_BYTES:
        raise ValueError("not a 16-byte auth secret")
    return raw


def load_private_key(text: str) -> ec.EllipticCurvePrivateKey:
    raw = b64url_decode(text.strip())
    if len(raw) != 32:
        raise ValueError("not a 32-byte private key")
    return ec.derive_private_key(int.from_bytes(raw), ec.SECP256R1())


def public_point(key: ec.EllipticCurvePrivateKey | ec.EllipticCurvePublicKey) -> bytes:
    public = key.public_key() if isinstance(key, ec.EllipticCurvePrivateKey) else key
    return public.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


# --- RFC 8291: message encryption -----------------------------------------------------


def _hkdf(*, salt: bytes, secret: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(secret)


def encrypt(
    plaintext: bytes,
    *,
    p256dh: str,
    auth: str,
    ephemeral: ec.EllipticCurvePrivateKey | None = None,
    salt: bytes | None = None,
) -> bytes:
    """The `aes128gcm` body for one device. `ephemeral` and `salt` are for the RFC's test
    vector only: reusing either for a second message breaks the encryption."""
    if len(plaintext) > MAX_PLAINTEXT:
        raise ValueError("payload too large for one push message")
    receiver = load_public_key(p256dh)
    ephemeral = ephemeral or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(_SALT_BYTES)
    sender_point = public_point(ephemeral)

    secret = _hkdf(
        salt=load_auth_secret(auth),
        secret=ephemeral.exchange(ec.ECDH(), receiver),
        info=b"WebPush: info\x00" + public_point(receiver) + sender_point,
        length=32,
    )
    key = _hkdf(salt=salt, secret=secret, info=b"Content-Encoding: aes128gcm\x00", length=16)
    nonce = _hkdf(salt=salt, secret=secret, info=b"Content-Encoding: nonce\x00", length=12)

    header = salt + _RECORD_SIZE.to_bytes(4) + bytes([len(sender_point)]) + sender_point
    # 0x02 marks the last record; there is only ever one.
    return header + AESGCM(key).encrypt(nonce, plaintext + b"\x02", None)


# --- RFC 8292: who is sending ---------------------------------------------------------


def vapid_token(
    key: ec.EllipticCurvePrivateKey, *, audience: str, subject: str, now: datetime
) -> str:
    claims = {"aud": audience, "exp": int((now + TOKEN_LIFETIME).timestamp()), "sub": subject}
    signed = ".".join(
        b64url_encode(json.dumps(part, separators=(",", ":")).encode())
        for part in ({"typ": "JWT", "alg": "ES256"}, claims)
    )
    # JWS wants the bare r and s; the library signs in DER.
    r, s = decode_dss_signature(key.sign(signed.encode(), ec.ECDSA(hashes.SHA256())))
    return f"{signed}.{b64url_encode(r.to_bytes(32) + s.to_bytes(32))}"


# --- sending --------------------------------------------------------------------------


class Outcome(StrEnum):
    SENT = "sent"
    GONE = "gone"  # The push service has forgotten this device: 404 or 410.
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Delivery:
    outcome: Outcome
    status: int | None = None
    error_type: str | None = None


class Sender(Protocol):
    def send(self, subscription: PushSubscription, payload: dict[str, str]) -> Delivery:
        """Push one message to one device. Called from several threads at once."""
        ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # urllib then raises the 3xx as an HTTPError


def _open(request: urllib.request.Request, timeout: float) -> int:
    # No proxy either: the allow-list is about where the connection really goes.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    with opener.open(request, timeout=timeout) as response:
        return response.status


class WebPushSender:
    def __init__(
        self,
        key: ec.EllipticCurvePrivateKey,
        *,
        subject: str,
        clock: Callable[[], datetime],
        open_request: Callable[[urllib.request.Request, float], int] = _open,
    ) -> None:
        self._key = key
        self._public = b64url_encode(public_point(key))
        self._subject = subject
        self._clock = clock
        self._open = open_request

    def send(self, subscription: PushSubscription, payload: dict[str, str]) -> Delivery:
        host = endpoint_host(subscription.endpoint)
        if host is None:
            return Delivery(Outcome.FAILED, error_type="EndpointNotAllowed")
        try:
            status = self._open(self._request(subscription, payload, host), TIMEOUT_SECONDS)
        except HTTPError as exc:
            exc.close()
            gone = exc.code in (404, 410)
            return Delivery(Outcome.GONE if gone else Outcome.FAILED, status=exc.code)
        except Exception as exc:  # Bad stored keys, DNS, TLS, a timeout: only this device's.
            return Delivery(Outcome.FAILED, error_type=type(exc).__name__)
        return Delivery(Outcome.SENT, status=status)

    def _request(
        self, subscription: PushSubscription, payload: dict[str, str], host: str
    ) -> urllib.request.Request:
        body = encrypt(
            json.dumps(payload, ensure_ascii=False).encode(),
            p256dh=subscription.p256dh,
            auth=subscription.auth,
        )
        token = vapid_token(
            self._key, audience=f"https://{host}", subject=self._subject, now=self._clock()
        )
        return urllib.request.Request(
            subscription.endpoint,
            data=body,
            method="POST",
            headers={
                "Authorization": f"vapid t={token}, k={self._public}",
                "Content-Encoding": "aes128gcm",
                "Content-Type": "application/octet-stream",
                "TTL": str(MESSAGE_TTL_SECONDS),
                "Urgency": "normal",
            },
        )
