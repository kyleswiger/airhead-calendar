"""Waiting on the network without letting it decide how long.

A streaming request has no total timeout: the SDK's `timeout` is the longest silence, and it
starts again on every byte. So the blocking work happens on a thread of its own, and the
caller waits on a queue for exactly as long as the budget allows.

A thread that is given up on is left to finish by itself: it notices at the next event, or
when the silence limit expires, and closes its own connection. Closing it from outside would
free a socket another thread is still reading, whose number the next connection could reuse.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from queue import Empty, SimpleQueue
from typing import Any


class OutOfTime(Exception):
    """The work was still going when its time was up."""


def within[T](seconds: float, work: Callable[[], T]) -> T:
    """`work()`, or `OutOfTime`. Whatever `work` raises is raised here."""
    done: SimpleQueue[tuple[Any, Exception | None]] = SimpleQueue()

    def run() -> None:
        try:
            done.put((work(), None))
        except Exception as exc:
            done.put((None, exc))

    threading.Thread(target=run, daemon=True).start()
    try:
        value, error = done.get(timeout=max(seconds, 0))
    except Empty:
        raise OutOfTime from None
    if error is not None:
        raise error
    return value


@dataclass(slots=True)
class Answer:
    """One model answer, or as much of it as arrived.

    When the answer was cut short, `content` holds only what is known to be complete.
    """

    content: list[Any] = field(default_factory=list)
    stop_reason: str | None = None
    usage: list[Any] = field(default_factory=list)
    # Calls in a finished answer whose input is not whole JSON after all.
    unusable: set[str] = field(default_factory=set)
    error: Exception | None = None  # the request or the stream broke
    out_of_time: bool = False


def read_answer(
    client: Any, request: Mapping[str, Any], *, time_left: Callable[[], float]
) -> Answer:
    """Stream one answer, for at most `time_left()`. Failures are returned, not raised."""
    feed: SimpleQueue[tuple[str, Any]] = SimpleQueue()
    abandoned = threading.Event()

    def read() -> None:
        try:
            with client.messages.stream(**request) as stream:
                for event in stream:
                    if abandoned.is_set():
                        return
                    feed.put(("event", event))
                feed.put(("final", stream.get_final_message()))
        except Exception as exc:
            feed.put(("error", exc))

    threading.Thread(target=read, daemon=True).start()
    parts = _Parts()
    while True:
        left = time_left()
        try:
            if left <= 0:
                raise Empty
            kind, item = feed.get(timeout=left)
        except Empty:
            abandoned.set()
            # What had already arrived still counts. Sized once: the stream may be endless.
            for _ in range(feed.qsize()):
                kind, item = feed.get()
                if kind == "final":
                    return parts.finished(item)
                if kind == "event":
                    parts.add(item)
            return parts.cut(out_of_time=True)
        if kind == "event":
            parts.add(item)
        elif kind == "final":
            return parts.finished(item)
        else:
            return parts.cut(error=item)


class _Parts:
    """The blocks of an answer as they close, with the raw input of each tool call.

    The raw text is what tells a finished call from one that was cut: the SDK parses partial
    JSON as far as it goes, and the API closes the block it was writing when it hits the
    output limit, so half a batch of events is otherwise indistinguishable from a whole one.
    """

    def __init__(self) -> None:
        self._raw: dict[int, str] = {}
        self._closed: list[tuple[Any, bool]] = []
        self._start_usage: Any = None

    def add(self, event: Any) -> None:
        kind = getattr(event, "type", None)
        if kind == "message_start":
            self._start_usage = event.message.usage
        elif kind == "content_block_delta" and event.delta.type == "input_json_delta":
            self._raw[event.index] = self._raw.get(event.index, "") + event.delta.partial_json
        elif kind == "content_block_stop":
            block = event.content_block
            whole = block.type != "tool_use" or _is_json(self._raw.get(event.index, ""))
            self._closed.append((block, whole))

    def finished(self, message: Any) -> Answer:
        broken = [block for block, whole in self._closed if not whole]
        content = list(message.content or [])
        if message.stop_reason == "max_tokens":
            content = self._complete()
        return Answer(
            content=content,
            stop_reason=message.stop_reason,
            usage=[message.usage],
            unusable={block.id for block in broken},
        )

    def cut(self, *, error: Exception | None = None, out_of_time: bool = False) -> Answer:
        # The start gives the input count and a token or so of output, the rest of which is
        # only reported at the end. A cut answer is therefore undercounted.
        return Answer(
            content=self._complete(),
            usage=[self._start_usage] if self._start_usage is not None else [],
            error=error,
            out_of_time=out_of_time,
        )

    def _complete(self) -> list[Any]:
        content = []
        for block, whole in self._closed:
            if not whole:
                break
            content.append(block)
        return content


def _is_json(raw: str) -> bool:
    try:
        json.loads(raw)
    except ValueError:
        return False
    return True
