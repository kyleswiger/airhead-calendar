"""`compact_history`: bounded, still-valid conversation history.

The trimmed history is replayed as the next request's `messages` prefix, so every
assertion here is ultimately "Bedrock would still accept this": it opens with a user
message, and no `tool_use` lost its `tool_result` (or the reverse).
"""

from __future__ import annotations

import json
from typing import Any

from airhead.history import MAX_HISTORY_TURNS, compact_history


def exchange(n: int, *, tools: int = 0, thinking: bool = False) -> list[dict[str, Any]]:
    """One person's message and everything the agent did about it."""
    out: list[dict[str, Any]] = [{"role": "user", "content": f"message {n}"}]
    for t in range(tools):
        content: list[dict[str, Any]] = []
        if thinking:
            content.append({"type": "thinking", "thinking": "hmm", "signature": "sig"})
        content.append({"type": "tool_use", "id": f"tu_{n}_{t}", "name": "get_agenda", "input": {}})
        out.append({"role": "assistant", "content": content})
        out.append(
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": f"tu_{n}_{t}", "content": "[]"}],
            }
        )
    final: list[dict[str, Any]] = []
    if thinking:
        final.append({"type": "redacted_thinking", "data": "opaque"})
    final.append({"type": "text", "text": f"reply {n}"})
    out.append({"role": "assistant", "content": final})
    return out


def conversation(turns: int, **kwargs: Any) -> list[dict[str, Any]]:
    return [m for n in range(turns) for m in exchange(n, **kwargs)]


def assert_valid_sequence(history: list[dict[str, Any]]) -> None:
    assert history[0]["role"] == "user"
    assert isinstance(history[0]["content"], str)  # opens on a person, not a tool_result
    uses: set[str] = set()
    results: set[str] = set()
    for i, message in enumerate(history):
        if not isinstance(message["content"], list):
            continue
        assert message["content"], "an empty content list is a 400"
        for block in message["content"]:
            if block["type"] == "tool_use":
                uses.add(block["id"])
                # Its result is in the very next message.
                following = history[i + 1]["content"]
                assert any(b.get("tool_use_id") == block["id"] for b in following)
            if block["type"] == "tool_result":
                results.add(block["tool_use_id"])
    assert uses == results


class TestTurnCap:
    def test_short_history_is_untouched(self):
        history = conversation(3, tools=1)
        assert compact_history(history) == history

    def test_keeps_the_last_n_exchanges(self):
        history = conversation(MAX_HISTORY_TURNS + 5, tools=2)
        trimmed = compact_history(history)
        firsts = [m["content"] for m in trimmed if isinstance(m["content"], str)]
        assert firsts == [f"message {n}" for n in range(5, MAX_HISTORY_TURNS + 5)]
        assert_valid_sequence(trimmed)

    def test_tool_pairs_survive_every_cut_point(self):
        for keep in range(1, 6):
            trimmed = compact_history(conversation(6, tools=3), max_turns=keep)
            assert len([m for m in trimmed if isinstance(m["content"], str)]) == keep
            assert_valid_sequence(trimmed)

    def test_a_tool_result_message_is_never_a_cut_point(self):
        # A result message that also carries text (what consecutive user messages
        # merge into) still answers the tool_use before it, so it stays attached.
        history = [
            *exchange(0),
            {"role": "user", "content": "message 1"},
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "tu", "name": "x", "input": {}}],
            },
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "tu", "content": "[]"},
                    {"type": "text", "text": "and also"},
                ],
            },
            {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
        ]
        trimmed = compact_history(history, max_turns=1)
        assert trimmed[0] == {"role": "user", "content": "message 1"}
        assert_valid_sequence(trimmed)

    def test_idempotent(self):
        once = compact_history(conversation(MAX_HISTORY_TURNS + 3, tools=1, thinking=True))
        assert compact_history(once) == once

    def test_empty(self):
        assert compact_history([]) == []
        assert compact_history(None) == []


class TestSizeCap:
    def test_drops_oldest_exchanges_until_it_fits(self):
        big = "x" * 5_000
        history = [
            m
            for n in range(4)
            for m in ({"role": "user", "content": f"{n}{big}"}, *exchange(n)[1:])
        ]
        trimmed = compact_history(history, max_chars=12_000)
        assert len(json.dumps(trimmed)) <= 12_000
        assert trimmed[0]["content"].startswith("2")
        assert_valid_sequence(trimmed)

    def test_one_exchange_over_the_cap_drops_everything(self):
        history = [{"role": "user", "content": "x" * 50_000}, *exchange(0)[1:]]
        assert compact_history(history, max_chars=10_000) == []


class TestThinking:
    def test_completed_exchanges_lose_their_thinking(self):
        trimmed = compact_history(conversation(3, tools=2, thinking=True))
        types = {b["type"] for m in trimmed if isinstance(m["content"], list) for b in m["content"]}
        assert "thinking" not in types
        assert "redacted_thinking" not in types
        # Everything else is intact.
        assert {"tool_use", "tool_result", "text"} <= types
        assert_valid_sequence(trimmed)

    def test_an_unfinished_tool_loop_keeps_its_thinking(self):
        # The loop hit MAX_ITERATIONS: the history ends on tool results, and the
        # assistant turn they answer is the one the API requires thinking on.
        history = conversation(2, tools=2, thinking=True)[:-1]
        trimmed = compact_history(history)
        assert trimmed[-1]["content"][0]["type"] == "tool_result"
        assert trimmed[-2]["content"][0]["type"] == "thinking"
        earlier = [m for m in trimmed[:-2] if m["role"] == "assistant"]
        assert all(b["type"] != "thinking" for m in earlier for b in m["content"])

    def test_a_thinking_only_message_is_dropped_not_emptied(self):
        history = [
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": [{"type": "thinking", "thinking": "t", "signature": "s"}],
            },
        ]
        assert compact_history(history) == [{"role": "user", "content": "hi"}]
