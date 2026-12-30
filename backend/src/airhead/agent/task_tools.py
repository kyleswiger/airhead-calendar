"""Agent tools for personal task lists (docs/TASKS-CONTRACT.md).

`airhead.agent.tools.build_tools` calls `build(ctx)` only when the service is present on
the context, and `airhead.agent.prompt.build_system` adds `PROMPT` on the same condition.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from airhead.agent.tools import ToolContext

PROMPT = ""


def build(ctx: ToolContext) -> list[Any]:
    """The tools for one turn, in a stable order."""
    return []
