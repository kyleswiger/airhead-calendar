"""AgentTurn persistence, held to one contract across both backends.

Same shape as `test_repo_contract.py`: every test runs once against SQLite and once
against DynamoDB-on-moto, because a turn written by one has to be readable by the
other and the audit log is the thing that has to survive a backend swap intact.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from anthropic.types.beta import BetaTextBlock, BetaToolUseBlock

from airhead.history import MAX_HISTORY_TURNS
from airhead.repo.sqlite import connect
from airhead.repo.turns import (
    TURN_TTL,
    AgentTurn,
    DynamoTurnRepo,
    PendingCall,
    SqliteTurnRepo,
    ToolCall,
    TurnRepo,
    TurnUsage,
)
from conftest import TEST_TABLE

HOUSEHOLD = "hh_1"
OTHER_HOUSEHOLD = "hh_2"
NOW = datetime(2026, 8, 5, 14, 30, tzinfo=UTC)


@dataclass(frozen=True)
class Backend:
    turns: TurnRepo
    name: str
    raw: Any  # sqlite3.Connection | dynamodb.Table, for the TTL attribute assertions


@pytest.fixture(params=["sqlite", "dynamo"])
def backend(request: pytest.FixtureRequest):
    if request.param == "sqlite":
        conn = connect(":memory:")
        yield Backend(turns=SqliteTurnRepo(conn, clock=lambda: NOW), name="sqlite", raw=conn)
        conn.close()
    else:
        resource = request.getfixturevalue("dynamo_resource")
        yield Backend(
            turns=DynamoTurnRepo(TEST_TABLE, resource=resource, clock=lambda: NOW),
            name="dynamo",
            raw=resource.Table(TEST_TABLE),
        )


def make_turn(
    turn_id: str,
    *,
    household_id: str = HOUSEHOLD,
    conversation_id: str = "cnv_1",
    actor: str = "mem_alex",
    created_at: datetime = NOW,
    message: str = "add soccer thursday at 4",
    reply: str | None = "Added soccer practice Thursday at 4:00 PM.",
    actions: list[ToolCall] | None = None,
    pending: PendingCall | None = None,
    history: list[dict[str, Any]] | None = None,
    usage: TurnUsage | None = None,
    confirmed_call_id: str | None = None,
    personal: bool = False,
) -> AgentTurn:
    return AgentTurn(
        turn_id=turn_id,
        household_id=household_id,
        conversation_id=conversation_id,
        actor_member_id=actor,
        created_at=created_at,
        message=message,
        reply=reply,
        actions=actions if actions is not None else [],
        pending=pending,
        history=history if history is not None else [],
        usage=usage or TurnUsage(),
        confirmed_call_id=confirmed_call_id,
        personal=personal,
    )


def ttl_values(backend: Backend) -> list[int]:
    """Every stored `ttl`, as the store actually holds it."""
    if backend.name == "sqlite":
        rows = backend.raw.execute("SELECT ttl FROM agent_turns").fetchall()
        return [r["ttl"] for r in rows]
    items = backend.raw.scan().get("Items", [])
    return [item["ttl"] for item in items if item.get("entity") == "agentTurn"]


def raw_history_json(backend: Backend) -> str:
    """The stored history exactly as the store holds it — the JSON string itself."""
    if backend.name == "sqlite":
        row = backend.raw.execute("SELECT history FROM agent_turns").fetchone()
        return row["history"]
    return _dynamo_turn_item(backend)["historyJson"]


def overwrite_history_json(backend: Backend, raw: str) -> None:
    """Plant a stored history the current writer would never produce."""
    if backend.name == "sqlite":
        backend.raw.execute("UPDATE agent_turns SET history = ?", (raw,))
        backend.raw.commit()
        return
    item = _dynamo_turn_item(backend)
    backend.raw.update_item(
        Key={"PK": item["PK"], "SK": item["SK"]},
        UpdateExpression="SET historyJson = :h",
        ExpressionAttributeValues={":h": raw},
    )


def _dynamo_turn_item(backend: Backend) -> dict[str, Any]:
    items = backend.raw.scan().get("Items", [])
    return next(item for item in items if item.get("entity") == "agentTurn")


class TestRoundTrip:
    def test_every_field_survives(self, backend):
        turn = make_turn(
            "turn_1",
            actions=[
                ToolCall(tool="create_event", status="ok", event_id="evt_1"),
                ToolCall(tool="delete_event", status="error", detail="not found"),
            ],
            history=[
                {"role": "user", "content": "add soccer thursday at 4"},
                {"role": "assistant", "content": [{"type": "text", "text": "Added."}]},
            ],
            usage=TurnUsage(input_tokens=1200, output_tokens=80, cache_read_input_tokens=980),
            confirmed_call_id="call_prev",
        )
        backend.turns.put(turn)

        stored = backend.turns.latest(HOUSEHOLD, "cnv_1")
        assert stored is not None
        assert stored.turn_id == "turn_1"
        assert stored.actor_member_id == "mem_alex"
        assert stored.created_at == NOW
        assert stored.message == "add soccer thursday at 4"
        assert stored.reply == "Added soccer practice Thursday at 4:00 PM."
        assert [(a.tool, a.status, a.event_id) for a in stored.actions] == [
            ("create_event", "ok", "evt_1"),
            ("delete_event", "error", None),
        ]
        assert stored.actions[1].detail == "not found"
        assert stored.pending is None
        assert stored.history[1]["content"][0]["text"] == "Added."
        assert stored.usage == TurnUsage(
            input_tokens=1200, output_tokens=80, cache_read_input_tokens=980
        )
        assert stored.confirmed_call_id == "call_prev"

    def test_pending_confirmation_survives(self, backend):
        backend.turns.put(
            make_turn(
                "turn_1",
                reply=None,
                pending=PendingCall(
                    call_id="call_a",
                    tool="delete_event",
                    summary='Delete "Soccer practice" on Thursday at 4:00 PM?',
                    event_id="evt_1",
                    args={"event_id": "evt_1", "all_day": False},
                ),
                actions=[ToolCall(tool="delete_event", status="pending_confirmation")],
            )
        )
        stored = backend.turns.latest(HOUSEHOLD, "cnv_1")
        assert stored is not None
        assert stored.reply is None
        assert stored.pending is not None
        assert stored.pending.call_id == "call_a"
        assert stored.pending.event_id == "evt_1"
        # The stored arguments are what an approval replays — types intact.
        assert stored.pending.args == {"event_id": "evt_1", "all_day": False}
        # A gated call is still recorded: the audit log says what was attempted.
        assert stored.actions[0].status == "pending_confirmation"

    def test_usage_reads_back_as_int(self, backend):
        # DynamoDB hands numbers back as Decimal, which is not what the wire model wants.
        backend.turns.put(make_turn("turn_1", usage=TurnUsage(input_tokens=5)))
        stored = backend.turns.latest(HOUSEHOLD, "cnv_1")
        assert type(stored.usage.input_tokens) is int


class TestLatest:
    def test_returns_the_newest_turn(self, backend):
        backend.turns.put(make_turn("turn_1", created_at=NOW))
        backend.turns.put(make_turn("turn_2", created_at=NOW + timedelta(seconds=30)))
        backend.turns.put(make_turn("turn_3", created_at=NOW + timedelta(seconds=60)))
        assert backend.turns.latest(HOUSEHOLD, "cnv_1").turn_id == "turn_3"

    def test_conversations_are_isolated(self, backend):
        backend.turns.put(make_turn("turn_1", conversation_id="cnv_a"))
        backend.turns.put(
            make_turn("turn_2", conversation_id="cnv_b", created_at=NOW + timedelta(seconds=30))
        )
        assert backend.turns.latest(HOUSEHOLD, "cnv_a").turn_id == "turn_1"
        assert backend.turns.latest(HOUSEHOLD, "cnv_b").turn_id == "turn_2"

    def test_unknown_conversation_is_none(self, backend):
        assert backend.turns.latest(HOUSEHOLD, "cnv_nope") is None

    def test_other_household_is_none(self, backend):
        backend.turns.put(make_turn("turn_1"))
        assert backend.turns.latest(OTHER_HOUSEHOLD, "cnv_1") is None


class TestListRecent:
    def test_newest_first(self, backend):
        for i in range(3):
            backend.turns.put(make_turn(f"turn_{i}", created_at=NOW + timedelta(minutes=i)))
        assert [t.turn_id for t in backend.turns.list_recent(HOUSEHOLD)] == [
            "turn_2",
            "turn_1",
            "turn_0",
        ]

    def test_limit(self, backend):
        for i in range(5):
            backend.turns.put(make_turn(f"turn_{i}", created_at=NOW + timedelta(minutes=i)))
        assert len(backend.turns.list_recent(HOUSEHOLD, limit=2)) == 2

    def test_member_filter(self, backend):
        backend.turns.put(make_turn("turn_alex", actor="mem_alex"))
        backend.turns.put(
            make_turn("turn_riley", actor="mem_riley", created_at=NOW + timedelta(minutes=1))
        )
        rows = backend.turns.list_recent(HOUSEHOLD, member_id="mem_riley")
        assert [t.turn_id for t in rows] == ["turn_riley"]

    def test_member_filter_looks_past_a_full_page_of_other_actors(self, backend):
        # The filter is applied after the read on DynamoDB, so a naive Limit would
        # return nothing here even though a match exists further back.
        backend.turns.put(make_turn("turn_old", actor="mem_riley", created_at=NOW))
        for i in range(1, 6):
            backend.turns.put(
                make_turn(f"turn_{i}", actor="mem_alex", created_at=NOW + timedelta(minutes=i))
            )
        rows = backend.turns.list_recent(HOUSEHOLD, member_id="mem_riley", limit=3)
        assert [t.turn_id for t in rows] == ["turn_old"]

    def test_a_personal_turn_is_for_its_actor_only(self, backend):
        backend.turns.put(make_turn("turn_open"))
        backend.turns.put(
            make_turn("turn_mine", personal=True, created_at=NOW + timedelta(minutes=1))
        )

        def seen(**kw):
            return [t.turn_id for t in backend.turns.list_recent(HOUSEHOLD, **kw)]

        assert seen(viewer="mem_alex") == ["turn_mine", "turn_open"]
        assert seen(viewer="mem_sam") == ["turn_open"]
        assert seen(viewer="mem_sam", member_id="mem_alex") == ["turn_open"]
        assert seen() == ["turn_open"]  # no viewer named: nobody's personal turns
        stored = backend.turns.latest(HOUSEHOLD, "cnv_1")
        assert stored is not None and stored.personal is True

    def test_hidden_turns_do_not_use_up_the_limit(self, backend):
        backend.turns.put(make_turn("turn_old"))
        for i in range(1, 6):
            backend.turns.put(
                make_turn(f"turn_{i}", personal=True, created_at=NOW + timedelta(minutes=i))
            )
        rows = backend.turns.list_recent(HOUSEHOLD, viewer="mem_sam", limit=3)
        assert [t.turn_id for t in rows] == ["turn_old"]

    def test_a_row_from_before_the_flag_is_not_personal(self, backend):
        backend.turns.put(make_turn("turn_1", personal=True))
        if backend.name == "sqlite":
            backend.raw.execute("ALTER TABLE agent_turns DROP COLUMN personal")
            turns = SqliteTurnRepo(backend.raw, clock=lambda: NOW)  # adds the column back
        else:
            item = _dynamo_turn_item(backend)
            del item["personal"]
            backend.raw.put_item(Item=item)
            turns = backend.turns
        (stored,) = turns.list_recent(HOUSEHOLD, viewer="mem_sam")
        assert stored.personal is False

    def test_other_household_is_excluded(self, backend):
        backend.turns.put(make_turn("turn_1"))
        backend.turns.put(make_turn("turn_2", household_id=OTHER_HOUSEHOLD))
        assert [t.turn_id for t in backend.turns.list_recent(HOUSEHOLD)] == ["turn_1"]


class TestTtl:
    def test_ttl_is_epoch_seconds_ninety_days_out(self, backend):
        # An ISO string here is the silent bug: DynamoDB ignores a non-numeric `ttl`
        # and the rows then live forever.
        backend.turns.put(make_turn("turn_1"))
        (ttl,) = ttl_values(backend)
        assert not isinstance(ttl, str)  # not "2026-11-03T14:30:00.000000Z"
        assert int(ttl) == int((NOW + TURN_TTL).timestamp())

    def test_ttl_is_ninety_days(self, backend):
        assert timedelta(days=90) == TURN_TTL

    def test_expired_turns_are_not_returned(self, backend):
        # DynamoDB's sweep runs up to 48h late, so both backends filter on read.
        stale = NOW - timedelta(days=100)
        backend.turns.put(make_turn("turn_old", created_at=stale))
        assert backend.turns.latest(HOUSEHOLD, "cnv_1") is None
        assert backend.turns.list_recent(HOUSEHOLD) == []

    def test_live_turns_are_returned(self, backend):
        backend.turns.put(make_turn("turn_new", created_at=NOW))
        assert backend.turns.latest(HOUSEHOLD, "cnv_1").turn_id == "turn_new"


class TestPurge:
    def test_sqlite_deletes_expired_rows(self):
        conn = connect(":memory:")
        turns = SqliteTurnRepo(conn)
        turns.put(make_turn("turn_old", created_at=datetime.now(UTC) - timedelta(days=100)))
        turns.put(make_turn("turn_new", conversation_id="cnv_2", created_at=datetime.now(UTC)))
        assert turns.purge_expired(HOUSEHOLD) == 1
        assert conn.execute("SELECT COUNT(*) c FROM agent_turns").fetchone()["c"] == 1
        conn.close()

    def test_dynamo_leaves_it_to_the_table(self, dynamo_resource):
        turns = DynamoTurnRepo(TEST_TABLE, resource=dynamo_resource)
        turns.put(make_turn("turn_1"))
        assert turns.purge_expired(HOUSEHOLD) == 0


class TestHistoryBound:
    def test_stored_history_keeps_only_the_recent_exchanges(self, backend):
        history: list[dict[str, Any]] = []
        for n in range(MAX_HISTORY_TURNS + 4):
            history.append({"role": "user", "content": f"message {n}"})
            history.append(
                {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "t", "signature": "s"},
                        {"type": "text", "text": f"reply {n}"},
                    ],
                }
            )
        backend.turns.put(make_turn("turn_1", history=history))
        stored = backend.turns.latest(HOUSEHOLD, "cnv_1").history
        assert stored[0] == {"role": "user", "content": "message 4"}
        assert len(stored) == 2 * MAX_HISTORY_TURNS
        assert all(b["type"] == "text" for m in stored[1::2] for b in m["content"])


class TestAttempts:
    """The daily-budget counter. Instants are pinned; nothing here reads the wall clock."""

    def test_counts_attempts_since_the_cutoff(self, backend):
        for minutes in (-90, -30, 0, 15):
            backend.turns.record_attempt(HOUSEHOLD, at=NOW + timedelta(minutes=minutes))
        assert backend.turns.count_attempts(HOUSEHOLD, since=NOW - timedelta(hours=2)) == 4
        assert backend.turns.count_attempts(HOUSEHOLD, since=NOW - timedelta(minutes=45)) == 3
        # Inclusive at the boundary: an attempt exactly at `since` counts.
        assert backend.turns.count_attempts(HOUSEHOLD, since=NOW) == 2

    def test_attempts_in_the_same_instant_do_not_collide(self, backend):
        backend.turns.record_attempt(HOUSEHOLD, at=NOW)
        backend.turns.record_attempt(HOUSEHOLD, at=NOW)
        assert backend.turns.count_attempts(HOUSEHOLD, since=NOW) == 2

    def test_households_are_counted_apart(self, backend):
        backend.turns.record_attempt(HOUSEHOLD, at=NOW)
        backend.turns.record_attempt(OTHER_HOUSEHOLD, at=NOW)
        assert backend.turns.count_attempts(HOUSEHOLD, since=NOW) == 1

    def test_attempts_are_not_turns(self, backend):
        # Attempt rows share the partition; the audit log and the head pointer must
        # not see them.
        backend.turns.record_attempt(HOUSEHOLD, at=NOW)
        backend.turns.put(make_turn("turn_1"))
        assert [t.turn_id for t in backend.turns.list_recent(HOUSEHOLD)] == ["turn_1"]
        assert backend.turns.latest(HOUSEHOLD, "cnv_1").turn_id == "turn_1"

    def test_dynamo_counts_across_pages(self, dynamo_resource):
        turns = DynamoTurnRepo(TEST_TABLE, resource=dynamo_resource, clock=lambda: NOW)
        for i in range(5):
            turns.record_attempt(HOUSEHOLD, at=NOW + timedelta(seconds=i))
        calls: list[dict[str, Any]] = []
        real_query = turns.table.query

        def paged_query(**kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            return real_query(**kwargs, Limit=2)

        turns.table.query = paged_query  # type: ignore[method-assign]
        assert turns.count_attempts(HOUSEHOLD, since=NOW) == 5
        assert len(calls) == 3

    def test_dynamo_attempt_rows_expire(self, dynamo_resource):
        turns = DynamoTurnRepo(TEST_TABLE, resource=dynamo_resource, clock=lambda: NOW)
        turns.record_attempt(HOUSEHOLD, at=NOW)
        (item,) = [
            i
            for i in dynamo_resource.Table(TEST_TABLE).scan()["Items"]
            if i["SK"].startswith("ATTEMPT#")
        ]
        assert int(item["ttl"]) == int((NOW + timedelta(days=2)).timestamp())


class TestProtocol:
    def test_both_backends_satisfy_the_protocol(self, backend):
        assert isinstance(backend.turns, TurnRepo)


class TestHistorySerialization:
    """Issue #5: turn 2 of a conversation was a reproducible 502.

    The runner appended the SDK's response blocks to `history` as objects, and
    `json.dumps(..., default=str)` stringified each one into its Python `repr()`.
    Nothing failed on write; the *next* turn replayed that history and Bedrock
    rejected it with a 400, which the route wrapped into a generic 502.
    """

    def test_sdk_blocks_are_stored_as_wire_shaped_json(self, backend):
        backend.turns.put(
            make_turn(
                "turn_1",
                history=[
                    {"role": "user", "content": "add soccer thursday at 4"},
                    {
                        "role": "assistant",
                        # The real SDK response types, not dicts — this is what the
                        # runner actually holds after a tool-calling turn.
                        "content": [
                            BetaTextBlock(type="text", text="Let me check."),
                            BetaToolUseBlock(
                                type="tool_use",
                                id="toolu_bdrk_1",
                                name="create_event",
                                input={"title": "Soccer practice", "tier": "T2"},
                            ),
                        ],
                    },
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "toolu_bdrk_1",
                                "content": "Saved.",
                            }
                        ],
                    },
                ],
            )
        )

        # Nothing reached the store as a `repr()`.
        stored_json = raw_history_json(backend)
        assert "BetaToolUseBlock" not in stored_json
        assert "BetaTextBlock" not in stored_json

        stored = backend.turns.latest(HOUSEHOLD, "cnv_1")
        assert stored is not None
        blocks = stored.history[1]["content"]
        assert all(isinstance(b, dict) for b in blocks)
        assert blocks[0] == {"type": "text", "text": "Let me check."}
        assert blocks[1] == {
            "type": "tool_use",
            "id": "toolu_bdrk_1",
            "name": "create_event",
            "input": {"title": "Soccer practice", "tier": "T2"},
        }
        # ...and it is still a valid request body on the way back out.
        assert json.loads(json.dumps(stored.history)) == stored.history

    def test_a_corrupted_stored_history_is_dropped_not_raised(self, backend, caplog):
        """Rows written before the fix must degrade to amnesia, not to a 502."""
        backend.turns.put(make_turn("turn_1"))
        overwrite_history_json(
            backend,
            json.dumps(
                [
                    {"role": "user", "content": "add soccer thursday at 4"},
                    {
                        "role": "assistant",
                        "content": [
                            "BetaToolUseBlock(id='toolu_bdrk_1', input={'title': 'Soccer "
                            "practice'}, name='create_event', type='tool_use')"
                        ],
                    },
                ]
            ),
        )

        with caplog.at_level(logging.WARNING):
            stored = backend.turns.latest(HOUSEHOLD, "cnv_1")

        assert stored is not None
        assert stored.turn_id == "turn_1"
        assert stored.history == []
        assert "turn_history_dropped" in caplog.text

    def test_unparseable_history_is_dropped_not_raised(self, backend, caplog):
        backend.turns.put(make_turn("turn_1"))
        overwrite_history_json(backend, "{not json at all")

        with caplog.at_level(logging.WARNING):
            stored = backend.turns.latest(HOUSEHOLD, "cnv_1")

        assert stored is not None
        assert stored.history == []
        assert "turn_history_unreadable" in caplog.text

    def test_a_well_formed_history_is_left_alone(self, backend):
        history = [
            {"role": "user", "content": "anything thursday?"},
            {"role": "assistant", "content": [{"type": "text", "text": "Nothing."}]},
        ]
        backend.turns.put(make_turn("turn_1", history=history))
        stored = backend.turns.latest(HOUSEHOLD, "cnv_1")
        assert stored is not None
        assert stored.history == history
