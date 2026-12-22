"""Fetch one document a person linked to, without becoming a way into the network.

The URL is attacker-controllable twice over: a person can paste anything, and a page they
paste can link to anything. docs/IMPORT-CONTRACT.md "Fetching" is the rule book. The part
that is easy to get wrong is the gap between checking a host and connecting to it, so the
address is resolved once per hop, checked, and handed to the transport, which never looks
the name up again.

Standard library on purpose: pinning needs control of the socket, and no HTTP client is a
declared runtime dependency of this package (the Anthropic SDK has already swapped the one
it bundles once).
"""

from __future__ import annotations

import base64
import binascii
import http.client
import io
import ipaddress
import re
import socket
import ssl
import time
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urljoin, urlsplit

from airhead.imports.types import (
    FETCH_TIMEOUT_SECONDS,
    MAX_FETCH_BYTES,
    MAX_REDIRECTS,
    ImportErrorCode,
)

__all__ = [
    "DocKind",
    "FetchError",
    "FetchedDocument",
    "Fetcher",
    "Hop",
    "HopResponse",
    "PinnedTransport",
    "is_public_address",
    "rewrite_share_link",
    "sniff",
    "url_label",
]

USER_AGENT = "airhead-calendar-import/1.0"
CONNECT_TIMEOUT_SECONDS = 4
_CHUNK = 64 * 1024
# Enough of an error page to recognise a bot challenge by its title.
_ERROR_BODY_BYTES = 64 * 1024
_TITLE_SEARCH_BYTES = 8 * 1024

BLOCKED = (
    "That site does not let automated readers in. "
    "Send the file itself, a direct link to it, or a screenshot."
)
NOT_SHARED = "That file is not shared publicly. Change its sharing to anyone with the link."
CALENDAR_NOT_SHARED = "That Google calendar is not public."
TOO_BIG_FOR_DRIVE = "Google Drive will not hand over a file that large. Upload the file instead."
DRIVE_FOLDER = "That link is a Google Drive folder. Send a link to each file instead."
NOT_PUBLIC_SITE = "That link does not point to a public website."
UNSUPPORTED = "That is not a page, PDF, image or calendar feed that can be read."


class FetchError(Exception):
    """A document that could not be read. `detail` is shown to the person as it is."""

    def __init__(self, code: ImportErrorCode, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


class DocKind(StrEnum):
    PDF = "pdf"
    IMAGE = "image"
    ICS = "ics"
    HTML = "html"
    TEXT = "text"


@dataclass(frozen=True, slots=True)
class FetchedDocument:
    kind: DocKind
    data: bytes
    media_type: str
    url: str  # where it finally came from; relative links resolve against this
    content_type: str = ""
    # Links the address itself carried and the fetch did not follow: a Google Calendar
    # embed can show several calendars, and only the first one is this document.
    extra_links: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Hop:
    """One request. `addresses` are the only places the transport may connect to."""

    host: str
    addresses: tuple[str, ...]
    target: str  # path and query
    headers: Mapping[str, str]
    timeout: float  # for the whole request, not per read


class HopResponse(Protocol):
    status: int
    headers: Mapping[str, str]  # lower-case names

    def read(self, amount: int) -> bytes:
        """Up to `amount` bytes as they arrive; empty at the end."""
        ...

    def close(self) -> None: ...


Resolver = Callable[[str], list[str]]
Transport = Callable[[Hop], HopResponse]


# --- addresses ----------------------------------------------------------------------


def is_public_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        # The tunnelling prefixes carry an IPv4 destination that the IPv6 flags do not see.
        # Mapped addresses are judged as the IPv4 they are; 6to4 and Teredo are refused by
        # `is_global`, NAT64 by `is_reserved`.
        if ip.ipv4_mapped is not None:
            return is_public_address(str(ip.ipv4_mapped))
        if ip.is_site_local or ip.sixtofour is not None or ip.teredo is not None:
            return False
    return ip.is_global and not (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def resolve(host: str) -> list[str]:
    found = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    # IPv4 first: a Lambda outside a VPC has no IPv6 route, and trying one wastes the budget.
    found.sort(key=lambda entry: entry[0] != socket.AF_INET)
    return list(dict.fromkeys(str(entry[4][0]) for entry in found))


# --- URLs ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Target:
    host: str
    host_header: str
    path_and_query: str


def _parse(url: str) -> _Target:
    bad = FetchError(ImportErrorCode.FETCH_FAILED, "That is not a link that can be opened.")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in url) or "\\" in url:
        raise bad
    try:
        parts = urlsplit(url)
        port = parts.port
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        raise bad from None
    if parts.scheme.lower() != "https":
        raise FetchError(ImportErrorCode.FETCH_FAILED, "Only https links can be read.")
    if "@" in parts.netloc:
        raise FetchError(
            ImportErrorCode.FETCH_FAILED, "Links with a user name or password are not opened."
        )
    if port not in (None, 443):
        raise FetchError(
            ImportErrorCode.FETCH_FAILED, "Links to an unusual port number are not opened."
        )
    if not host or "%" in host or any(c.isspace() for c in host):
        raise bad
    if ":" not in host:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            raise bad from None
    path = quote(parts.path or "/", safe="%/:=&~+!$,;'@()*[]")
    query = quote(parts.query, safe="%/:=&?~+!$,;'@()*[]")
    return _Target(
        host=host,
        host_header=f"[{host}]" if ":" in host else host,
        path_and_query=f"{path}?{query}" if query else path,
    )


def url_label(url: str) -> str:
    """Host and path. The query is left out: it is where share links keep their keys."""
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname or ""
    except ValueError:
        return "link"
    path = parts.path if parts.path != "/" else ""
    return "".join(c for c in f"{host}{path}" if c.isprintable())[:200] or "link"


_DRIVE_FILE = re.compile(r"^/(?:a/[^/]+/)?file/(?:u/\d+/)?d/([\w-]+)")
_DOCS_FILE = re.compile(
    r"^/(?:a/[^/]+/)?(document|spreadsheets|presentation)/(?:u/\d+/)?d/(?!e/)([\w-]+)"
)
_DRIVE_FOLDER = re.compile(r"^/(?:drive/)?(?:u/\d+/)?(?:folders/|folderview)")


def rewrite_share_link(url: str) -> str:
    """The public download address behind a Google share link; anything else unchanged."""
    url = url.strip()
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        query = parse_qs(parts.query)
    except ValueError:
        return url
    if parts.scheme.lower() != "https" or "@" in parts.netloc:
        return url  # `_parse` refuses these; do not launder them into something acceptable

    if host == "drive.google.com":
        match = _DRIVE_FILE.match(parts.path)
        file_id = match.group(1) if match else None
        if parts.path.rstrip("/") == "/open":
            file_id = query.get("id", [None])[0]
        if file_id:
            wanted = {"export": "download", "id": file_id}
            # Files shared before 2021 cannot be opened without it.
            if key := query.get("resourcekey"):
                wanted["resourcekey"] = key[0]
            return f"https://drive.google.com/uc?{urlencode(wanted)}"

    if host == "docs.google.com" and (match := _DOCS_FILE.match(parts.path)):
        app, file_id = match.groups()
        wanted = {"format": "pdf"}
        if key := query.get("resourcekey"):
            wanted["resourcekey"] = key[0]
        return f"https://docs.google.com/{app}/d/{file_id}/export?{urlencode(wanted)}"

    if calendars := _google_calendars(url):
        return calendars[0]
    return url


def _google_calendars(url: str) -> list[str]:
    """The public feeds of every calendar a Google Calendar embed or share link shows."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    on_calendar = host == "calendar.google.com" or (
        host == "www.google.com" and parts.path.startswith("/calendar/")
    )
    if not on_calendar or "/ical/" in parts.path:
        return []
    ids = [_calendar_id(v) for k, v in parse_qsl(parts.query) if k in ("src", "cid")]
    return [
        f"https://calendar.google.com/calendar/ical/{quote(i, safe='')}/public/basic.ics"
        for i in dict.fromkeys(i for i in ids if i)
    ]


def _calendar_id(value: str) -> str | None:
    if "@" in value:
        return value
    # Newer share links carry the same id in unpadded base64.
    try:
        padded = value + "=" * (-len(value) % 4)
        decoded = base64.b64decode(padded, altchars=b"-_", validate=True).decode("ascii")
    except (binascii.Error, ValueError):
        return None
    return decoded if "@" in decoded and decoded.isprintable() else None


# --- what came back -----------------------------------------------------------------

_HTML_TAG = re.compile(rb"<(?:!doctype html|html|head|body)\b", re.I)


def _starts_like_html(head: bytes) -> bool:
    """Whether `head` opens with an HTML tag, after any leading comments.

    The comments are skipped by hand. As one regex (zero or more comments, then the tag) this
    backtracked exponentially on a page that opens with a run of comments and no HTML tag:
    26 empty comments held the interpreter for seconds, 40 for longer than the job can
    run, and a regex match cannot be interrupted by the time budget.
    """
    pos = 0
    while head.startswith(b"<!--", pos):
        end = head.find(b"-->", pos + 4)
        if end < 0:
            return False
        pos = end + 3
        while head[pos : pos + 1].isspace():
            pos += 1
    return _HTML_TAG.match(head, pos) is not None


_TEXT_TYPES = ("text/plain", "text/csv", "text/markdown")


def sniff(data: bytes, content_type: str = "") -> tuple[DocKind, str] | None:
    """What the bytes are. The header is only believed for formats with no signature."""
    if b"%PDF-" in data[:1024]:
        return DocKind.PDF, "application/pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return DocKind.IMAGE, "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return DocKind.IMAGE, "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return DocKind.IMAGE, "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return DocKind.IMAGE, "image/webp"

    head = data[:2048].removeprefix(b"\xef\xbb\xbf").lstrip()
    if head[:15].upper() == b"BEGIN:VCALENDAR":
        return DocKind.ICS, "text/calendar"
    if b"\x00" in head:
        return None
    if _starts_like_html(head):
        return DocKind.HTML, "text/html"
    declared = content_type.partition(";")[0].strip().lower()
    if declared in ("text/html", "application/xhtml+xml") and b"<" in data:
        return DocKind.HTML, "text/html"
    if declared in _TEXT_TYPES and head:
        return DocKind.TEXT, "text/plain"
    return None


_TITLE = re.compile(rb"<title[^>]*>(.*?)</title>", re.I | re.S)
_CHALLENGE_TITLES = (
    b"just a moment",
    b"attention required! | cloudflare",
    b"access denied",
    b"pardon our interruption",
    b"are you a robot",
    b"verify you are human",
    b"security check",
)


def _is_challenge(headers: Mapping[str, str], body: bytes) -> bool:
    # Judged on the title, not on the challenge scripts: Cloudflare also adds those to
    # ordinary pages that it serves without any challenge.
    if headers.get("cf-mitigated", "").strip().lower() == "challenge":
        return True
    # A title sits at the top of a page. The short slice also bounds the search: over the
    # whole error body, a page of unclosed <title> tags costs seconds per document.
    match = _TITLE.search(body[:_TITLE_SEARCH_BYTES])
    title = b" ".join(match.group(1).lower().split()) if match else b""
    return title.startswith(_CHALLENGE_TITLES)


# --- the fetcher --------------------------------------------------------------------


@dataclass(slots=True)
class Fetcher:
    """`resolver`, `transport` and `clock` are injectable so tests never leave the process."""

    resolver: Resolver = resolve
    transport: Transport = field(default_factory=lambda: PinnedTransport())
    clock: Callable[[], float] = time.monotonic

    def __call__(self, url: str, *, max_bytes: int = MAX_FETCH_BYTES) -> FetchedDocument:
        return self.fetch(url, max_bytes=max_bytes)

    def fetch(self, url: str, *, max_bytes: int = MAX_FETCH_BYTES) -> FetchedDocument:
        """Read one document. Raises `FetchError`, and nothing else, when it cannot."""
        _parse(url.strip())  # judge what the person sent before rewriting it
        if _is_drive_folder(url):
            raise FetchError(ImportErrorCode.UNSUPPORTED_TYPE, DRIVE_FOLDER)
        current = rewrite_share_link(url)
        rewritten = current != url.strip()
        not_shared = CALENDAR_NOT_SHARED if "/calendar/ical/" in current else NOT_SHARED

        seen: set[str] = set()
        for _ in range(MAX_REDIRECTS + 1):
            if current in seen:
                raise FetchError(ImportErrorCode.FETCH_FAILED, "That link redirects in a loop.")
            seen.add(current)
            target = _parse(current)
            if target.host == "accounts.google.com":
                raise FetchError(ImportErrorCode.FETCH_BLOCKED, not_shared)

            deadline = self.clock() + FETCH_TIMEOUT_SECONDS
            addresses = self._checked_addresses(target.host)
            response = self._send(target, addresses, deadline)
            try:
                location = response.headers.get("location")
                if response.status in (301, 302, 303, 307, 308) and location:
                    # Header bytes arrive as latin-1; percent-encode what was really sent.
                    location = quote(
                        location.strip(), safe="%/:=&?#~+!$,;'@()*[]", encoding="latin-1"
                    )
                    try:
                        current = urljoin(current, location).partition("#")[0]
                    except ValueError:
                        raise FetchError(
                            ImportErrorCode.FETCH_FAILED, "That link redirects to a bad address."
                        ) from None
                    continue
                self._check_status(response, deadline, not_shared if rewritten else None)
                body = self._read(response, max_bytes, deadline)
            finally:
                response.close()
            return self._document(url, current, response.headers, body, rewritten, not_shared)
        raise FetchError(ImportErrorCode.FETCH_FAILED, "That link redirects too many times.")

    def _checked_addresses(self, host: str) -> tuple[str, ...]:
        try:
            addresses = self.resolver(host)
        except (OSError, UnicodeError):
            addresses = []
        if not addresses:
            raise FetchError(ImportErrorCode.FETCH_FAILED, "That website could not be found.")
        # One bad answer condemns the name. A mix of public and private addresses is what a
        # rebinding attack looks like, and no real calendar host has one.
        if not all(is_public_address(a) for a in addresses):
            raise FetchError(ImportErrorCode.FETCH_FAILED, NOT_PUBLIC_SITE)
        return tuple(addresses)

    def _send(self, target: _Target, addresses: tuple[str, ...], deadline: float) -> HopResponse:
        hop = Hop(
            host=target.host,
            addresses=addresses,
            target=target.path_and_query,
            headers={
                "Host": target.host_header,
                "User-Agent": USER_AGENT,
                "Accept": "*/*",
                "Accept-Encoding": "identity",
                "Connection": "close",
            },
            timeout=max(deadline - self.clock(), 0.001),
        )
        with _readable_errors():
            return self.transport(hop)

    def _check_status(self, response: HopResponse, deadline: float, not_shared: str | None) -> None:
        status = response.status
        if 200 <= status < 300:
            return
        if status in (401, 403, 429):
            detail = not_shared if not_shared and status != 429 else BLOCKED
            raise FetchError(ImportErrorCode.FETCH_BLOCKED, detail)
        if _is_challenge(response.headers, self._error_body(response, deadline)):
            raise FetchError(ImportErrorCode.FETCH_BLOCKED, BLOCKED)
        if status in (404, 410):
            raise FetchError(
                ImportErrorCode.FETCH_FAILED, not_shared or "There is nothing at that link."
            )
        raise FetchError(
            ImportErrorCode.FETCH_FAILED, f"That site answered with an error ({status})."
        )

    def _error_body(self, response: HopResponse, deadline: float) -> bytes:
        body = b""
        try:
            while len(body) < _ERROR_BODY_BYTES and self.clock() < deadline:
                chunk = response.read(_CHUNK)
                if not chunk:
                    break
                body += chunk
        except (OSError, http.client.HTTPException):
            pass  # the status already says it failed; the body only refines the reason
        return body

    def _read(self, response: HopResponse, max_bytes: int, deadline: float) -> bytes:
        too_large = FetchError(
            ImportErrorCode.TOO_LARGE, f"That file is over {_megabytes(max_bytes)}."
        )
        declared = response.headers.get("content-length", "")
        length = int(declared) if re.fullmatch(r"[0-9]{1,15}", declared) else None
        if length is not None and length > max_bytes:
            raise too_large

        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        if encoding not in ("", "identity", "gzip", "x-gzip"):
            raise FetchError(ImportErrorCode.FETCH_FAILED, "That site sent an unreadable answer.")
        # Asked for identity, but some file hosts store the compressed copy and send it anyway.
        inflate = zlib.decompressobj(31) if encoding.endswith("gzip") else None

        body = bytearray()
        received = 0
        with _readable_errors():
            while True:
                chunk = response.read(_CHUNK)
                if self.clock() >= deadline:
                    raise TimeoutError
                if not chunk:
                    break
                received += len(chunk)
                # `max_length` keeps a small compressed file from expanding past the cap.
                body += inflate.decompress(chunk, max_bytes + 1 - len(body)) if inflate else chunk
                if len(body) > max_bytes or received > max_bytes:
                    raise too_large
        if (length is not None and received < length) or (inflate and not inflate.eof):
            raise FetchError(ImportErrorCode.FETCH_FAILED, "The download was cut off part way.")
        return bytes(body)

    def _document(
        self,
        asked: str,
        final: str,
        headers: Mapping[str, str],
        body: bytes,
        rewritten: bool,
        not_shared: str,
    ) -> FetchedDocument:
        content_type = headers.get("content-type", "")
        found = sniff(body, content_type)
        if found is None:
            raise FetchError(ImportErrorCode.UNSUPPORTED_TYPE, UNSUPPORTED)
        kind, media_type = found
        if kind is DocKind.HTML:
            if _is_challenge(headers, body):
                raise FetchError(ImportErrorCode.FETCH_BLOCKED, BLOCKED)
            if rewritten:
                # A file was asked for and a page came back, with a 200: Google's way of
                # saying "sign in" or "too big to scan".
                if b"virus scan warning" in body[:_ERROR_BODY_BYTES].lower():
                    raise FetchError(ImportErrorCode.FETCH_FAILED, TOO_BIG_FOR_DRIVE)
                raise FetchError(ImportErrorCode.FETCH_BLOCKED, not_shared)
        return FetchedDocument(
            kind=kind,
            data=body,
            media_type=media_type,
            url=final,
            content_type=content_type,
            extra_links=tuple(_google_calendars(asked.strip())[1:]),
        )


def _is_drive_folder(url: str) -> bool:
    parts = urlsplit(url.strip())
    return (parts.hostname or "").lower() == "drive.google.com" and bool(
        _DRIVE_FOLDER.match(parts.path)
    )


def _megabytes(size: int) -> str:
    return f"{size / (1024 * 1024):.0f} MB" if size >= 1024 * 1024 else "the size limit"


class _readable_errors:
    """Turn what a socket can raise into the one exception callers handle."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, kind: object, exc: BaseException | None, trace: object) -> None:
        if isinstance(exc, TimeoutError):
            raise FetchError(
                ImportErrorCode.FETCH_FAILED, "That site took too long to answer."
            ) from exc
        if isinstance(exc, ssl.SSLError):
            raise FetchError(
                ImportErrorCode.FETCH_FAILED, "A secure connection to that site could not be made."
            ) from exc
        if isinstance(exc, OSError | http.client.HTTPException | zlib.error):
            raise FetchError(
                ImportErrorCode.FETCH_FAILED, "That site could not be reached."
            ) from exc


# --- the real transport -------------------------------------------------------------


@dataclass(slots=True)
class PinnedTransport:
    """HTTPS to an address that already passed the check.

    The name is used for SNI, the certificate and the Host header, never for a lookup.
    """

    port: int = 443
    context: ssl.SSLContext | None = None

    def __call__(self, hop: Hop) -> HopResponse:
        if self.context is None:
            self.context = ssl.create_default_context()
        deadline = time.monotonic() + hop.timeout
        raw = self._connect(hop.addresses, deadline)
        try:
            raw.settimeout(_remaining(deadline))
            tls = self.context.wrap_socket(raw, server_hostname=hop.host)
        except BaseException:
            raw.close()
            raise
        try:
            conn = http.client.HTTPConnection(hop.host)
            conn.auto_open = 0  # it must never open a connection of its own
            conn.sock = _DeadlineSocket(tls, deadline)  # type: ignore[assignment]
            conn.putrequest("GET", hop.target, skip_host=True, skip_accept_encoding=True)
            for name, value in hop.headers.items():
                conn.putheader(name, value)
            conn.endheaders()
            return _PinnedResponse(conn.getresponse(), tls)
        except BaseException:
            tls.close()
            raise

    def _connect(self, addresses: tuple[str, ...], deadline: float) -> socket.socket:
        failure: OSError = OSError("no address")
        for address in addresses:
            try:
                return socket.create_connection(
                    (address, self.port),
                    timeout=min(_remaining(deadline), CONNECT_TIMEOUT_SECONDS),
                )
            except OSError as exc:
                failure = exc
        raise failure


class _PinnedResponse:
    def __init__(self, response: http.client.HTTPResponse, sock: ssl.SSLSocket) -> None:
        self._response = response
        self._sock = sock
        self.status = response.status
        self.headers = {k.lower(): v for k, v in response.getheaders()}

    def read(self, amount: int) -> bytes:
        # `read1`, not `read`: at most one wait on the network, so the caller gets to check
        # its size cap and its clock between chunks.
        return self._response.read1(amount)

    def close(self) -> None:
        self._response.close()
        self._sock.close()


def _remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


class _DeadlineSocket:
    """What `http.client` needs of a socket, with one deadline over every wait.

    A socket timeout restarts on each byte received, so a server that drips its headers one
    byte at a time would never trip it.
    """

    def __init__(self, sock: ssl.SSLSocket, deadline: float) -> None:
        self._sock = sock
        self._deadline = deadline

    def sendall(self, data: bytes) -> None:
        self._sock.settimeout(_remaining(self._deadline))
        self._sock.sendall(data)

    def makefile(self, mode: str) -> io.BufferedReader:
        del mode  # always "rb"
        return io.BufferedReader(_DeadlineReader(self._sock, self._deadline))

    def close(self) -> None:
        """`http.client` closes early on `Connection: close`; the response still needs it."""


class _DeadlineReader(io.RawIOBase):
    def __init__(self, sock: ssl.SSLSocket, deadline: float) -> None:
        self._sock = sock
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: memoryview) -> int:  # type: ignore[override]
        self._sock.settimeout(_remaining(self._deadline))
        return self._sock.recv_into(buffer)
