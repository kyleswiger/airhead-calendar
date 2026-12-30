"""Web Push against the RFCs: the published test vector, a receiver written here from the
standard library's HMAC, and the endpoints a hostile client might store."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.message import Message
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.error import HTTPError, URLError

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from airhead.reminders import webpush
from airhead.reminders.webpush import (
    Delivery,
    Outcome,
    WebPushSender,
    b64url_decode,
    b64url_encode,
    encrypt,
    endpoint_host,
    load_private_key,
    public_point,
    vapid_token,
)
from airhead.repo.reminders import PushSubscription

NOW = datetime(2026, 9, 1, 21, 0, tzinfo=UTC)

# RFC 8291, section 5 and appendix A. Published example keys, not anybody's.
PLAINTEXT = b"When I grow up, I want to be a watermelon"
AS_PRIVATE = "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"  # gitleaks:allow
UA_PRIVATE = "q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94"  # gitleaks:allow
UA_PUBLIC = (
    "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
)
SALT = "DGv6ra1nlYgDCS1FRnbzlw"
AUTH = "BTBZMqHH6r4Tts7J_aSIgg"  # gitleaks:allow
MESSAGE = (
    "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
    "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
    "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
)


def _hkdf(salt: bytes, secret: bytes, info: bytes, length: int) -> bytes:
    prk = hmac.new(salt, secret, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


def decrypt(body: bytes, *, private: str = UA_PRIVATE, auth: str = AUTH) -> bytes:
    """What the browser does with a message."""
    salt, sender = body[:16], body[21:86]
    assert body[16:21] == (4096).to_bytes(4) + bytes([65])
    key = load_private_key(private)
    shared = key.exchange(
        ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender)
    )
    info = b"WebPush: info\x00" + public_point(key) + sender
    secret = _hkdf(b64url_decode(auth), shared, info, 32)
    cek = _hkdf(salt, secret, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, secret, b"Content-Encoding: nonce\x00", 12)
    padded = AESGCM(cek).decrypt(nonce, body[86:], None)
    assert padded[-1:] == b"\x02"
    return padded[:-1]


# --- encryption --------------------------------------------------------------


def test_the_rfc_8291_vector() -> None:
    body = encrypt(
        PLAINTEXT,
        p256dh=UA_PUBLIC,
        auth=AUTH,
        ephemeral=load_private_key(AS_PRIVATE),
        salt=b64url_decode(SALT),
    )
    assert b64url_encode(body) == MESSAGE
    assert decrypt(body) == PLAINTEXT


def test_every_message_has_its_own_key_and_salt() -> None:
    bodies = [encrypt(PLAINTEXT, p256dh=UA_PUBLIC, auth=AUTH) for _ in range(2)]
    assert bodies[0][:16] != bodies[1][:16]
    assert bodies[0][21:86] != bodies[1][21:86]
    assert [decrypt(b) for b in bodies] == [PLAINTEXT] * 2


def test_the_largest_payload_fits_one_push_message() -> None:
    body = encrypt(b"x" * webpush.MAX_PLAINTEXT, p256dh=UA_PUBLIC, auth=AUTH)
    assert len(body) == 4096
    with pytest.raises(ValueError):
        encrypt(b"x" * (webpush.MAX_PLAINTEXT + 1), p256dh=UA_PUBLIC, auth=AUTH)


@pytest.mark.parametrize(
    "p256dh",
    [
        "",
        "not base64!",
        UA_PUBLIC[:-2],  # 64 bytes
        b64url_encode(b"\x02" + b64url_decode(UA_PUBLIC)[1:33]),  # compressed
        b64url_encode(b"\x06" + b64url_decode(UA_PUBLIC)[1:]),  # hybrid prefix
        b64url_encode(b"\x04" + b"\x01" * 64),  # not on the curve
    ],
)
def test_a_bad_device_key_is_refused(p256dh: str) -> None:
    with pytest.raises(ValueError):
        webpush.load_public_key(p256dh)


@pytest.mark.parametrize("auth", ["", "AAAA", AUTH + "AAAA", "*" * 22])
def test_a_bad_auth_secret_is_refused(auth: str) -> None:
    with pytest.raises(ValueError):
        webpush.load_auth_secret(auth)


@pytest.mark.parametrize("key", ["", "AAAA", b64url_encode(bytes(32)), b64url_encode(b"\xff" * 32)])
def test_a_bad_private_key_is_refused_without_quoting_it(key: str) -> None:
    with pytest.raises(ValueError) as caught:
        load_private_key(key)
    assert not key or key not in str(caught.value)


# --- VAPID -------------------------------------------------------------------


def verified_claims(token: str, public_key: str) -> dict[str, Any]:
    header, claims, signature = token.split(".")
    raw = b64url_decode(signature)
    assert len(raw) == 64
    webpush.load_public_key(public_key).verify(
        encode_dss_signature(int.from_bytes(raw[:32]), int.from_bytes(raw[32:])),
        f"{header}.{claims}".encode(),
        ec.ECDSA(hashes.SHA256()),
    )
    assert json.loads(b64url_decode(header)) == {"typ": "JWT", "alg": "ES256"}
    return json.loads(b64url_decode(claims))


def test_the_token_verifies_with_the_public_key() -> None:
    key = load_private_key(AS_PRIVATE)
    public = b64url_encode(public_point(key))
    # r and s are padded to 32 bytes each; enough signatures to meet a short one.
    for _ in range(300):
        token = vapid_token(
            key, audience="https://web.push.apple.com", subject="https://example.com", now=NOW
        )
        assert verified_claims(token, public) == {
            "aud": "https://web.push.apple.com",
            "exp": int((NOW + timedelta(hours=12)).timestamp()),
            "sub": "https://example.com",
        }
    with pytest.raises(InvalidSignature):
        verified_claims(token, UA_PUBLIC)


# --- the allow-list ----------------------------------------------------------


@pytest.mark.parametrize(
    ("endpoint", "host"),
    [
        ("https://web.push.apple.com/QGuQyavXutnMH-x_y=", "web.push.apple.com"),
        ("https://eu.push.apple.com/abc", "eu.push.apple.com"),
        ("https://fcm.googleapis.com/fcm/send/abc:APA91b-x_y", "fcm.googleapis.com"),
        (
            "https://updates.push.services.mozilla.com/wpush/v2/gAAA",
            "updates.push.services.mozilla.com",
        ),
        (
            "https://wns2-by3p.notify.windows.com/w/?token=BQY%2f%3d&x=1",
            "wns2-by3p.notify.windows.com",
        ),
    ],
)
def test_known_push_services_are_allowed(endpoint: str, host: str) -> None:
    assert endpoint_host(endpoint) == host


@pytest.mark.parametrize(
    "endpoint",
    [
        "",
        "http://web.push.apple.com/x",
        "HTTPS://web.push.apple.com/x",
        "ftp://web.push.apple.com/x",
        "//web.push.apple.com/x",
        "https:web.push.apple.com/x",
        "https:///web.push.apple.com/x",
        "https://web.push.apple.com",
        "https://example.com/x",
        "https://example.com/https://web.push.apple.com/x",
        "https://example.com?https://web.push.apple.com/",
        "https://example.com#.push.apple.com/",
        "https://web.push.apple.com.example.com/x",
        "https://evilpush.apple.com/x",
        "https://push.apple.com/x",
        "https://notify.windows.com/x",
        "https://.notify.windows.com/x",
        "https://x.fcm.googleapis.com/x",
        "https://googleapis.com/x",
        "https://user@web.push.apple.com/x",
        "https://user:pw@web.push.apple.com/x",
        "https://web.push.apple.com@example.com/x",
        "https://web.push.apple.com:8443/x",
        "https://web.push.apple.com:80/x",
        "https://web.push.apple.com:/x",
        "https://web.push.apple.com./x",
        "https://127.0.0.1/x",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/x",
        "https://2130706433/x",
        "https://localhost/x",
        "https://example.com\\.push.apple.com/x",
        "https://example.com%2f.push.apple.com/x",
        "https://example.com\t.push.apple.com/x",
        "https://web.push.apple.com/x\r\nHost: example.com",
        "https://web.push.apple.com/x y",
        "https://web.push.apple.com/x\n",
        " https://web.push.apple.com/x",
        "https://web.push.apple.com/x#y",
        "https://w\u0435b.push.apple.com/x",
        "https://web.push.apple.com/\u00e9",
        "https://web.push.apple.com/" + "x" * 2048,
    ],
)
def test_anything_else_is_not(endpoint: str) -> None:
    assert endpoint_host(endpoint) is None


# --- sending -----------------------------------------------------------------

SUBSCRIPTION = PushSubscription(
    household_id="hh_family",
    member_id="mem_alex",
    endpoint="https://web.push.apple.com/secret-path",
    p256dh=UA_PUBLIC,
    auth=AUTH,
    created_at=NOW,
)


class FakeOpen:
    def __init__(self, answer: int | Exception = 201) -> None:
        self.answer = answer
        self.requests: list[tuple[urllib.request.Request, float]] = []

    def __call__(self, request: urllib.request.Request, timeout: float) -> int:
        self.requests.append((request, timeout))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def sender(open_request: FakeOpen) -> WebPushSender:
    return WebPushSender(
        load_private_key(AS_PRIVATE),
        subject="https://example.com",
        clock=lambda: NOW,
        open_request=open_request,
    )


def http_error(code: int) -> HTTPError:
    return HTTPError(SUBSCRIPTION.endpoint, code, "no", Message(), None)


def test_the_request_a_push_service_gets() -> None:
    fake = FakeOpen()
    payload = {"title": "Airhead", "body": "Gutters – été"}
    assert sender(fake).send(SUBSCRIPTION, payload) == Delivery(Outcome.SENT, status=201)
    ((request, timeout),) = fake.requests
    assert (request.get_method(), request.full_url, timeout) == (
        "POST",
        SUBSCRIPTION.endpoint,
        10.0,
    )
    headers = {k.lower(): v for k, v in request.header_items()}
    assert headers["ttl"] == "43200"
    assert headers["urgency"] == "normal"
    assert headers["content-encoding"] == "aes128gcm"
    scheme, token, key = headers["authorization"].split(" ")
    public = key.removeprefix("k=")
    assert (scheme, public) == ("vapid", b64url_encode(public_point(load_private_key(AS_PRIVATE))))
    claims = verified_claims(token.removeprefix("t=").rstrip(","), public)
    assert claims["aud"] == "https://web.push.apple.com"
    assert isinstance(request.data, bytes)
    assert json.loads(decrypt(request.data)) == payload


@pytest.mark.parametrize(
    ("answer", "delivery"),
    [
        (http_error(404), Delivery(Outcome.GONE, status=404)),
        (http_error(410), Delivery(Outcome.GONE, status=410)),
        (http_error(302), Delivery(Outcome.FAILED, status=302)),
        (http_error(403), Delivery(Outcome.FAILED, status=403)),
        (http_error(500), Delivery(Outcome.FAILED, status=500)),
        (URLError("no route"), Delivery(Outcome.FAILED, error_type="URLError")),
        (TimeoutError(), Delivery(Outcome.FAILED, error_type="TimeoutError")),
    ],
)
def test_what_an_answer_means(answer: Exception, delivery: Delivery) -> None:
    assert sender(FakeOpen(answer)).send(SUBSCRIPTION, {}) == delivery


def test_a_stored_endpoint_is_checked_again_before_it_is_called() -> None:
    fake = FakeOpen()
    bad = PushSubscription(
        household_id="hh_family",
        member_id="mem_alex",
        endpoint="https://169.254.169.254/latest/meta-data",
        p256dh=UA_PUBLIC,
        auth=AUTH,
        created_at=NOW,
    )
    assert sender(fake).send(bad, {}).outcome is Outcome.FAILED
    assert fake.requests == []


@pytest.fixture
def local_server() -> Iterator[tuple[str, list[str]]]:
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen.append(self.path)
            self.send_response(302 if self.path == "/moved" else 201)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        do_GET = do_POST

        def log_message(self, *args: Any) -> None: ...

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", seen
    server.shutdown()
    server.server_close()


def test_a_redirect_is_not_followed(
    local_server: tuple[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    base, seen = local_server
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")  # must not be used either
    monkeypatch.delenv("no_proxy", raising=False)
    ok = urllib.request.Request(f"{base}/ok", data=b"x", method="POST")
    assert webpush._open(ok, 5) == 201
    moved = urllib.request.Request(f"{base}/moved", data=b"x", method="POST")
    with pytest.raises(HTTPError) as caught:
        webpush._open(moved, 5)
    caught.value.close()
    assert caught.value.code == 302
    assert seen == ["/ok", "/moved"]
