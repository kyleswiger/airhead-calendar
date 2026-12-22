"""Read the calendars a person sent and propose the events that matter to them.

A manual tool loop rather than the SDK's runner, because the interesting part is what
happens between the calls: a link is opened only if a document or the person offered it, an
answer cut off by the output limit still gives up its finished batches, and the whole job
has to end before the Lambda does.

The model has no calendar tools, so the worst a hostile document can do is suggest a bad
draft to someone who is about to review the list.
"""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

from airhead.history import to_wire_content
from airhead.imports.extract_prompt import (
    CLOSING,
    CONTINUE,
    READ_LINK,
    RECORD,
    SYSTEM_PROMPT,
    TOOLS,
    fenced,
    heading,
    image_block,
    one_line,
    pdf_block,
    request_text,
    text_block,
)
from airhead.imports.extract_stream import OutOfTime, read_answer, within
from airhead.imports.extract_validate import DraftCollector
from airhead.imports.fetch import (
    UNSUPPORTED,
    DocKind,
    FetchedDocument,
    Fetcher,
    FetchError,
    rewrite_share_link,
    sniff,
    url_label,
)
from airhead.imports.fetch_html import MAX_TEXT_CHARS, Link, decode_text, read_html
from airhead.imports.fetch_ics import read_ics
from airhead.imports.types import (
    MAX_DOCUMENTS_PER_JOB,
    MAX_DRAFTS,
    MAX_FETCH_BYTES,
    MAX_TOTAL_DOCUMENT_BYTES,
    ExtractionRequest,
    ExtractionResult,
    Extractor,
    ImportErrorCode,
    LoadedSource,
    SourceKindIn,
    SourceOutcome,
    SourceStatus,
)

__all__ = ["build_extractor"]

log = logging.getLogger("airhead.imports")

# The Lambda has 300 s. What is left over is for the worker's own reads and writes.
TIME_BUDGET_SECONDS = 240.0
# Not worth starting another round trip with less than this.
MIN_TURN_SECONDS = 15.0
# No bytes for this long is a dead connection. Tool input is streamed as it is written
# (`eager_input_streaming`), so a long batch is not mistaken for one.
STALL_SECONDS = 60.0
# Requests in a row that bring nothing before giving up.
MAX_ATTEMPTS = 3
RETRY_PAUSE_SECONDS = 2.0
# Room for a full list at one batch per answer, plus the links. The clock is the real limit.
MAX_TURNS = 30
MAX_LINK_ATTEMPTS = MAX_DOCUMENTS_PER_JOB
# What a phone shows above the list without pushing it off the screen.
MAX_SUMMARY_CHARS = 300
MIN_OWN_WORDS_CHARS = 100

# Bedrock: 5 MB of base64 per image, 20 MB per request. The margin on the second is for the
# prompt, the tool schemas and the model's own answers, which are all sent again each turn.
MAX_IMAGE_BASE64 = 5_000_000
MAX_REQUEST_CHARS = 18_500_000

# SDK releases from 2.0 default to API version 2026-10-21, which Bedrock does not accept for
# models numbered 4.6 or lower. This is the version every Claude model on Bedrock takes, and
# what earlier SDKs send anyway.
BEDROCK_API_VERSION = "bedrock-2023-05-31"

_URL = re.compile(r"https://[^\s<>\"'\\]+", re.I)


class Fetch(Protocol):
    def __call__(self, url: str, *, max_bytes: int = ...) -> FetchedDocument: ...


def build_extractor(
    *,
    client: Any,
    model: str,
    effort: str = "medium",
    max_tokens: int = 32000,
    fetch: Fetch | None = None,
    time_budget: float = TIME_BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> Extractor:
    """`client` is an Anthropic client (legacy `AnthropicBedrock` in production)."""
    return _ModelExtractor(
        client=client,
        model=model,
        effort=effort,
        max_tokens=max_tokens,
        fetch=fetch or Fetcher(),
        time_budget=time_budget,
        clock=clock,
    )


@dataclass(frozen=True, slots=True)
class _ModelExtractor:
    client: Any
    model: str
    effort: str
    max_tokens: int
    fetch: Fetch
    time_budget: float
    clock: Callable[[], float]

    def extract(self, request: ExtractionRequest) -> ExtractionResult:
        return _Run(config=self, request=request).execute()


@dataclass(slots=True)
class _Run:
    """One import, from its sources to a result. Holds everything the guards look at."""

    config: _ModelExtractor
    request: ExtractionRequest
    collector: DraftCollector = field(init=False)
    deadline: float = field(init=False)
    messages: list[dict[str, Any]] = field(default_factory=list)
    # Documents the model has been shown, by the number it knows them by.
    labels: dict[int, str] = field(default_factory=dict)
    bytes_read: int = 0
    request_chars: int = 0
    inputs: list[SourceOutcome] = field(default_factory=list)
    linked: list[SourceOutcome] = field(default_factory=list)
    # Every link the model may open, with its link text. Nothing else is ever fetched for it.
    offered: dict[str, str] = field(default_factory=dict)
    note_links: list[str] = field(default_factory=list)
    # What became of each address already tried, so it is not fetched twice.
    tried: dict[str, str] = field(default_factory=dict)
    link_attempts: int = 0
    refused_links: int = 0
    summary: str = ""
    declined: bool = False
    ran_out_of_time: bool = False
    incomplete: bool = False
    input_tokens: int = 0
    output_tokens: int = 0

    def __post_init__(self) -> None:
        self.deadline = self.config.clock() + self.config.time_budget
        self.collector = DraftCollector(
            member_ids={m.member_id for m in self.request.roster}, today=self.request.today
        )

    def execute(self) -> ExtractionResult:
        for found in _URL.findall(self.request.note):
            url = _exact(found.rstrip(".,;:!?)]}"))
            self._offer(Link("", url))
            self.note_links.append(url)

        documents: list[dict[str, Any]] = []
        for source in self.request.sources:
            blocks, outcome = self._load(source)
            documents += blocks
            self.inputs.append(outcome)

        # With nothing readable there is still a point in asking if the note has a link.
        if self.labels or self._unread_note_links():
            intro = request_text(
                note=self.request.note,
                roster=self.request.roster,
                for_member_id=self.request.for_member_id,
                today=self.request.today,
                tz=self.request.tz,
            )
            self._say([text_block(intro), *documents, text_block(self._closing())])
            self._converse()
        result = self._result()
        self._log(result)
        return result

    def _closing(self) -> str:
        extra = self._unread_note_links()
        if not extra:
            return CLOSING
        return f"The note also gives these links: {' '.join(extra)}\n{CLOSING}"

    def _unread_note_links(self) -> list[str]:
        return [url for url in self.note_links if _key(url) not in self.tried]

    # --- reading documents ----------------------------------------------------------

    def _load(
        self, source: LoadedSource, link_text: str = ""
    ) -> tuple[list[dict[str, Any]], SourceOutcome]:
        """The blocks to show the model, and what to tell the person. Never raises."""
        outcome = SourceOutcome(source.label, source.kind, SourceStatus.OK)
        key = _key(source.url) if source.url else None
        if key is not None and key in self.tried:
            outcome.status = SourceStatus.SKIPPED
            outcome.detail = "The same link was already read."
            return [], outcome
        try:
            blocks, outcome.detail = self._read(source, link_text)
        except FetchError as exc:
            too_large = exc.code is ImportErrorCode.TOO_LARGE
            outcome.status = SourceStatus.SKIPPED if too_large else SourceStatus.FAILED
            outcome.detail = exc.detail
            outcome.error_code = exc.code
            blocks = []
        except Exception as exc:
            # Parsing a stranger's file: one that trips a parser must not cost the others.
            log.warning("import_source_unreadable", extra={"error": type(exc).__name__})
            outcome.status = SourceStatus.FAILED
            outcome.detail = "It could not be read."
            outcome.error_code = ImportErrorCode.FETCH_FAILED
            blocks = []
        if key is not None:
            self.tried[key] = (
                f"It is document {len(self.labels)}, which you already have."
                if blocks
                else f"It could not be read: {outcome.detail}"
            )
        return blocks, outcome

    def _read(
        self, source: LoadedSource, link_text: str
    ) -> tuple[list[dict[str, Any]], str | None]:
        if len(self.labels) >= MAX_DOCUMENTS_PER_JOB:
            raise FetchError(
                ImportErrorCode.TOO_LARGE,
                f"Skipped: only {MAX_DOCUMENTS_PER_JOB} documents can be read at once.",
            )
        no_room = FetchError(
            ImportErrorCode.TOO_LARGE,
            "Skipped: together these documents are too large to read at once.",
        )
        room = MAX_TOTAL_DOCUMENT_BYTES - self.bytes_read
        if room <= 0:
            raise no_room

        no_time = FetchError(ImportErrorCode.TIMEOUT, "There was no time left to read this.")
        if source.kind is SourceKindIn.URL:
            if self._time_left() < MIN_TURN_SECONDS:
                raise no_time
            cap = min(MAX_FETCH_BYTES, room)
            try:
                # Each hop has its own limit, but six hops and a slow name server add up.
                document = within(
                    self._time_left(), lambda: self.config.fetch(source.url or "", max_bytes=cap)
                )
            except OutOfTime:
                raise no_time from None
            except FetchError as exc:
                if exc.code is ImportErrorCode.TOO_LARGE and room < MAX_FETCH_BYTES:
                    raise no_room from exc
                raise
        else:
            data = source.data or b""
            found = sniff(data, source.content_type or "")
            if found is None:
                raise FetchError(ImportErrorCode.UNSUPPORTED_TYPE, UNSUPPORTED)
            document = FetchedDocument(found[0], data, found[1], url="")
        if len(document.data) > room:
            raise no_room

        try:
            # Megabytes of hostile markup can keep a parser busy for seconds.
            body, links, detail = within(self._time_left(), lambda: self._render(document))
        except OutOfTime:
            raise no_time from None
        number = len(self.labels) + 1
        blocks = [text_block(heading(number, source.label, link_text)), body(number)]
        size = sum(_block_chars(block) for block in blocks)
        if self.request_chars + size > MAX_REQUEST_CHARS:
            raise no_room

        self.labels[number] = source.label
        self.bytes_read += len(document.data)
        self.request_chars += size
        for link in links:
            self._offer(link)
        return blocks, detail

    def _render(
        self, document: FetchedDocument
    ) -> tuple[Callable[[int], dict[str, Any]], list[Link], str | None]:
        """How to show it (given its number), the links it offers, and any caveat."""
        data = document.data
        if document.kind is DocKind.PDF:
            # One unreadable PDF makes the API reject the whole request, readable ones and all.
            if b"/Encrypt" in data:
                raise FetchError(
                    ImportErrorCode.UNSUPPORTED_TYPE,
                    "That PDF is protected, so it cannot be read. Send a screenshot instead.",
                )
            block = pdf_block(data)
            return lambda _: block, [], None

        if document.kind is DocKind.IMAGE:
            if (len(data) + 2) // 3 * 4 > MAX_IMAGE_BASE64:
                raise FetchError(
                    ImportErrorCode.TOO_LARGE,
                    "That image is too large to read. Send a smaller copy or a screenshot.",
                )
            picture = image_block(data, document.media_type)
            return lambda _: picture, [], None

        links = [Link("another calendar in the same link", url) for url in document.extra_links]
        cut = False
        if document.kind is DocKind.ICS:
            feed = read_ics(data, tz=self.request.tz, today=self.request.today)
            text, cut = feed.text, feed.truncated
        elif document.kind is DocKind.HTML:
            page = read_html(data, base_url=document.url, content_type=document.content_type)
            text, cut = page.text, page.truncated
            links += page.links
            if not text and not links:
                raise FetchError(
                    ImportErrorCode.FETCH_FAILED,
                    "That page has no text to read. Send a PDF or a screenshot of it instead.",
                )
        else:
            whole = decode_text(data, document.content_type)
            text, cut = whole[:MAX_TEXT_CHARS], len(whole) > MAX_TEXT_CHARS

        if cut:
            text += "\n\n[The rest is too long to show.]"
        if links:
            listed = "\n".join(f"- {link.text or '(no text)'}: {link.url}" for link in links)
            text += f"\n\nLinks on this page:\n{listed}"
        detail = "It is very long, so only the first part was read." if cut else None
        return lambda number: text_block(fenced(number, text)), links, detail

    def _offer(self, link: Link) -> None:
        url = _exact(link.url)
        if _is_https(url):
            self.offered.setdefault(url, link.text)

    # --- the conversation -----------------------------------------------------------

    def _converse(self) -> None:
        # The SDK's own retries know nothing of the deadline, so they are done here instead.
        client = self.config.client.with_options(max_retries=0)
        failures = 0  # in a row, with nothing to show for them
        for _ in range(MAX_TURNS):
            if self._time_left() < MIN_TURN_SECONDS:
                self.ran_out_of_time = True
                return
            answer = read_answer(client, self._request(), time_left=self._time_left)
            self._count(answer.usage)

            if answer.out_of_time or answer.error or answer.stop_reason == "max_tokens":
                done = _through_last_call(answer.content)
                if done:
                    self._answered(done, set())
                if answer.out_of_time:
                    self.ran_out_of_time = True
                    return
                failures = 0 if done else failures + 1
                if answer.error is not None:
                    log.warning(
                        "import_extract_retry", extra={"error": type(answer.error).__name__}
                    )
                if failures >= MAX_ATTEMPTS or not _worth_retrying(answer.error):
                    # With nothing recorded the job has failed and the worker should say so.
                    # With forty events in hand, one lost request should not discard them.
                    if answer.error is not None and not len(self.collector):
                        raise answer.error
                    self.incomplete = True
                    return
                if done or answer.error is None:
                    self._say([text_block(CONTINUE)])
                else:
                    pause = RETRY_PAUSE_SECONDS * 2 ** (failures - 1)
                    time.sleep(max(min(pause, self._time_left()), 0))
                continue

            failures = 0
            if answer.stop_reason == "tool_use":
                self._answered(answer.content, answer.unusable)
            elif answer.stop_reason in ("end_turn", "stop_sequence"):
                self.summary = _visible_text(answer.content)
                return
            elif answer.stop_reason == "refusal":
                self.declined = True
                return
            else:
                # Context full, a schema the server could not enforce, or a reason newer than
                # this code. None of them promises that the content is whole.
                log.warning("import_extract_stopped", extra={"stop_reason": answer.stop_reason})
                self.incomplete = True
                return
        self.incomplete = True

    def _answered(self, content: list[Any], unusable: set[str]) -> None:
        self.messages.append({"role": "assistant", "content": to_wire_content(content)})
        self._say(self._run_tools(content, unusable))

    def _request(self) -> dict[str, Any]:
        config = self.config
        request: dict[str, Any] = {
            "model": config.model,
            "max_tokens": config.max_tokens,
            "system": SYSTEM_PROMPT,
            "tools": TOOLS,
            "messages": self._cacheable_messages(),
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": config.effort},
            # The longest silence, not the longest answer: `read_answer` keeps the deadline.
            "timeout": min(STALL_SECONDS, self._time_left()),
        }
        if "anthropic." in config.model:  # a Bedrock id; elsewhere the version is a header
            request["extra_body"] = {"anthropic_version": BEDROCK_API_VERSION}
        return request

    def _cacheable_messages(self) -> list[dict[str, Any]]:
        """The conversation with its breakpoints: the documents, and everything so far.

        Every turn sends all the PDFs again. Cached, they cost a tenth from the second on.
        """
        messages = [{**m, "content": list(m["content"])} for m in self.messages]
        for message in (messages[0], messages[-1]):
            message["content"][-1] = {
                **message["content"][-1],
                "cache_control": {"type": "ephemeral"},
            }
        return messages

    def _say(self, blocks: list[dict[str, Any]]) -> None:
        if self.messages and self.messages[-1]["role"] == "user":
            self.messages[-1]["content"] += blocks
        else:
            self.messages.append({"role": "user", "content": blocks})

    def _count(self, reported: list[Any]) -> None:
        # `input_tokens` alone leaves out whatever the cache handled, which is most of it.
        cached = ("cache_creation_input_tokens", "cache_read_input_tokens")
        for usage in reported:
            for name in ("input_tokens", *cached):
                self.input_tokens += getattr(usage, name, 0) or 0
            self.output_tokens += getattr(usage, "output_tokens", 0) or 0

    def _time_left(self) -> float:
        return self.deadline - self.config.clock()

    # --- the tools ------------------------------------------------------------------

    def _run_tools(self, content: list[Any], unusable: set[str]) -> list[dict[str, Any]]:
        """One result per call, then the documents they opened.

        The documents follow the results instead of sitting inside them so that a linked PDF
        reaches the model in exactly the form an uploaded one does.
        """
        results: list[dict[str, Any]] = []
        documents: list[dict[str, Any]] = []
        for block in content:
            if getattr(block, "type", None) != "tool_use":
                continue
            args = block.input if isinstance(block.input, dict) else {}
            ok, text = False, "There is no such tool."
            if block.id in unusable:
                text = "Nothing done: the input was not valid JSON. Send it again."
            elif block.name == RECORD:
                ok, text = self._record(args)
            elif block.name == READ_LINK:
                opened, ok, text = self._open_link(args.get("url"))
                documents += opened
            result = {"type": "tool_result", "tool_use_id": block.id, "content": text}
            results.append(result if ok else {**result, "is_error": True})
        return results + documents

    def _record(self, args: dict[str, Any]) -> tuple[bool, str]:
        if not self.labels:
            return False, "Nothing recorded: no document has been read, so nothing shows these."
        events = args.get("events")
        saved = self.collector.add_all(events, self.labels)
        left_out = (len(events) if isinstance(events, list) else 1) - saved
        text = f"Saved {saved}."
        if left_out:
            text += (
                f" Left out {left_out}: already saved, outside the dates the calendar takes,"
                " or not valid. Do not send them again."
            )
        if len(self.collector) >= MAX_DRAFTS:
            text += " The list is full. Stop recording and finish with the summary."
        return True, text

    def _open_link(self, raw: object) -> tuple[list[dict[str, Any]], bool, str]:
        url = _exact(raw) if isinstance(raw, str) else ""
        # An exact match, query string included. A looser one would let a document have the
        # model carry something from the note to a server of the document's choosing.
        if url not in self.offered:
            self.refused_links += 1
            return (
                [],
                False,
                (
                    "Refused. Only a link that appears in the person's note or in a document you "
                    "have read can be opened, copied exactly."
                ),
            )
        if (before := self.tried.get(_key(url))) is not None:
            return [], False, before
        if self.link_attempts >= MAX_LINK_ATTEMPTS:
            return [], False, "No more links can be opened. Work with the documents you have."
        self.link_attempts += 1
        source = LoadedSource(kind=SourceKindIn.URL, label=url_label(url), url=url)
        blocks, outcome = self._load(source, self.offered[url])
        self.linked.append(outcome)
        if not blocks:
            return [], False, f"It could not be read: {outcome.detail}"
        return blocks, True, f"Opened. It is document {len(self.labels)}, below."

    # --- the result -----------------------------------------------------------------

    def _result(self) -> ExtractionResult:
        drafts = self.collector.drafts
        code, message = (None, None) if drafts else self._nothing_to_show()
        return ExtractionResult(
            drafts=drafts,
            summary=self._summary(len(drafts)) if drafts else "",
            sources=[*self.inputs, *self.linked],
            error_code=code,
            error_message=message,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
        )

    def _summary(self, found: int) -> str:
        facts = []
        if self.ran_out_of_time:
            facts.append("Some events may be missing: there was not enough time.")
        elif self.incomplete or self.declined:
            facts.append("Some events may be missing: the reading stopped early.")
        return _brief(self.summary or f"Found {_events(found)}.", [*facts, *self._left_out()])

    def _left_out(self) -> list[str]:
        """What the checks removed, which the model's own summary cannot know."""
        counts = [
            (self.collector.out_of_window, "past or too far ahead"),
            (self.collector.invalid, "with an unusable date"),
            (self.collector.over_limit, f"over the limit of {MAX_DRAFTS}"),
        ]
        said = [f"{n} {why}" for n, why in counts if n]
        return [f"Left out: {', '.join(said)}."] if said else []

    def _nothing_to_show(self) -> tuple[ImportErrorCode, str]:
        if self.declined:
            return ImportErrorCode.MODEL_ERROR, "The reader declined to work with these documents."
        if not self.labels:
            failed = [o for o in [*self.inputs, *self.linked] if o.error_code]
            if failed:
                first = failed[0]
                detail = first.detail or "It could not be read."
                if len(failed) > 1:
                    detail = f"None of the {len(failed)} sources could be read. {detail}"
                return first.error_code or ImportErrorCode.FETCH_FAILED, detail
        if self.ran_out_of_time:
            return ImportErrorCode.TIMEOUT, "Reading this took too long. Try fewer documents."
        if self.incomplete:
            return ImportErrorCode.MODEL_ERROR, "The reading stopped before any event was found."
        return ImportErrorCode.NO_EVENTS_FOUND, _brief(
            self.summary or "No matching events were found.", self._left_out()
        )

    def _log(self, result: ExtractionResult) -> None:
        # Counts only (contract rule 7): titles, the note and addresses are household PII.
        log.info(
            "import_extract",
            extra={
                "sources": len(self.inputs),
                "linked": len(self.linked),
                "source_statuses": dict(Counter(o.status.value for o in result.sources)),
                "source_errors": dict(
                    Counter(o.error_code.value for o in result.sources if o.error_code)
                ),
                "document_bytes": self.bytes_read,
                "drafts": len(result.drafts),
                "invalid": self.collector.invalid,
                "out_of_window": self.collector.out_of_window,
                "duplicates": self.collector.duplicates,
                "over_limit": self.collector.over_limit,
                "refused_links": self.refused_links,
                "incomplete": self.incomplete or self.ran_out_of_time or self.declined,
                "error_code": result.error_code.value if result.error_code else None,
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
            },
        )


def _is_https(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.lower() == "https" and bool(parts.hostname)


def _exact(url: str) -> str:
    """The address as offered. A fragment never reaches the server, so it does not count."""
    return url.strip().partition("#")[0]


def _key(url: str) -> str:
    """One name per document: a file's viewer page and its download are the same thing."""
    return rewrite_share_link(_exact(url))


def _through_last_call(content: list[Any]) -> list[Any]:
    """Up to and including the last tool call; an answer must end on one to be continued."""
    last = max(
        (i for i, b in enumerate(content) if getattr(b, "type", None) == "tool_use"), default=-1
    )
    return content[: last + 1]


def _visible_text(content: list[Any]) -> str:
    text = " ".join(
        b.text for b in content if getattr(b, "type", None) == "text" and getattr(b, "text", "")
    )
    return one_line(text, 10 * MAX_SUMMARY_CHARS)


def _brief(words: str, facts: list[str]) -> str:
    """The model's words, shortened to leave room for the facts, which are never cut."""
    tail = " ".join(facts)
    room = MAX_SUMMARY_CHARS - (len(tail) + 1 if tail else 0)
    return " ".join(filter(None, [_shorten(words, max(room, MIN_OWN_WORDS_CHARS)), tail]))


def _shorten(text: str, limit: int) -> str:
    """Whole sentences up to the limit, or whole words when even the first is too long."""
    if len(text) <= limit:
        return text
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s)", text[: limit + 1])]
    if ends:
        return text[: ends[-1]]
    return text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:") + "\u2026"


def _worth_retrying(error: Exception | None) -> bool:
    """A refused request will be refused again; a busy server or a dropped line may not."""
    status = getattr(error, "status_code", None)
    return not isinstance(status, int) or status in (408, 409, 429) or status >= 500


def _block_chars(block: dict[str, Any]) -> int:
    if block["type"] == "text":
        return len(block["text"].encode())
    return len(block["source"]["data"])


def _events(count: int) -> str:
    return f"{count} event" if count == 1 else f"{count} events"
