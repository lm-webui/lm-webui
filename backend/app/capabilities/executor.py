"""executor — compatibility adapter: walks an ExecutionPlan via the unified execution engine."""
from __future__ import annotations

from typing import AsyncGenerator

from app.chat.events import ModelEvent


async def execute_plan(plan, ctx) -> AsyncGenerator[ModelEvent, None]:
    """Run the plan's capabilities/tools through app.execution.engine (same status events)."""
    from app.execution.engine import run
    async for event in run(plan, ctx):
        yield event
