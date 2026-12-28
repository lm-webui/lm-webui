"""Unified execution engine — runs planned modality capabilities and external tools through one
lifecycle, yielding the existing `status` ModelEvents so streaming stays compatible."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import AsyncGenerator

from app.chat.events import ModelEvent

from .registry import get_executor
from .task import ExecutionResult, ExecutionTask, TaskStatus, TaskType

logger = logging.getLogger(__name__)


def _limits() -> tuple[float, int]:
    """(default network-tool timeout seconds, retries) from config, with safe fallbacks."""
    try:
        from app.core.config_manager import get_config
        ex = get_config().execution
        return float(ex.default_timeout), int(ex.max_retries)
    except Exception:
        return 120.0, 1


def build_tasks(plan, ctx) -> list[ExecutionTask]:
    """Derive the ordered task list from an ExecutionPlan.

    External tool steps (`url_fetch`, `web_search`, `video`) only appear when the Tool Router
    enabled them — the planner carries those decisions, the engine never decides routing.
    """
    timeout, retries = _limits()
    tasks: list[ExecutionTask] = []
    req = getattr(ctx, "chat_request", None)
    has_refs = bool(req and getattr(req, "file_references", None))
    tool_inputs = getattr(plan, "tool_inputs", None) or {}

    if plan.file_context and has_refs:
        tasks.append(ExecutionTask(
            id="file_context", type=TaskType.MODALITY, target="file_context",
            stage="file_context", message="Reading attachment…"))
    if plan.retrieve:
        tasks.append(ExecutionTask(
            id="retrieve", type=TaskType.MODALITY, target="retrieve",
            stage="retrieve", message="Retrieving documents…"))
    if getattr(plan, "latent_retrieve", False):
        tasks.append(ExecutionTask(
            id="latent_retrieve", type=TaskType.MODALITY, target="latent_retrieve",
            stage="retrieve", message="Retrieving documents…"))
    if plan.vision:
        tasks.append(ExecutionTask(
            id="vision", type=TaskType.MODALITY, target="vision",
            stage="vision", message="Reading image…"))
    if getattr(plan, "url_fetch", False):
        tasks.append(ExecutionTask(
            id="url_fetch", type=TaskType.TOOL, target="url_fetch",
            stage="url_fetch", message="Reading webpage…", input=tool_inputs.get("url_fetch", {}),
            timeout=timeout, retries=retries))
    if plan.search:
        # Web search runs last so, combined with RAG/vision, results follow the file/image context.
        tasks.append(ExecutionTask(
            id="web_search", type=TaskType.TOOL, target="web_search",
            stage="search", message="Searching the web…", input=tool_inputs.get("web_search", {}),
            timeout=timeout, retries=retries))
    if getattr(plan, "transcribe", False):
        # Video download + ASR can legitimately run past the network-tool timeout: no timeout here.
        tasks.append(ExecutionTask(
            id="video", type=TaskType.TOOL, target="video",
            stage="transcribe", message="Transcribing video…", input=tool_inputs.get("video", {})))
    return tasks


def _sources_of(output) -> list[dict]:
    """Source provenance carried out of a task result (URLs/titles only)."""
    items = getattr(output, "items", None)
    if isinstance(items, list):
        return [{"title": it.get("title") or it.get("url") or "", "url": it.get("url") or ""}
                for it in items if isinstance(it, dict)]
    url = getattr(output, "url", "")
    if url:
        return [{"title": getattr(output, "title", "") or url, "url": url}]
    return []


async def run_task(task: ExecutionTask, ctx) -> ExecutionResult:
    """Run one task through the lifecycle PENDING→VALIDATING→READY→RUNNING→outcome.

    Failures are captured into the result (never swallowed silently) so independent steps can
    continue; cancellation propagates after marking the task CANCELLED.
    """
    fn = get_executor(task.target)
    task.mark_started()
    task.transition(TaskStatus.VALIDATING)
    if fn is None:
        task.mark_duration()
        task.transition(TaskStatus.FAILED)
        logger.error("exec task=%s failed: no executor registered for target=%s", task.id, task.target)
        return ExecutionResult(task.id, TaskStatus.FAILED, error=f"no executor for {task.target}")
    if task.type is TaskType.TOOL and not task.input:
        # Tool input comes from the Tool Router; empty input means routing did not supply one.
        task.mark_duration()
        task.transition(TaskStatus.FAILED)
        logger.error("exec task=%s failed validation: missing input for target=%s", task.id, task.target)
        return ExecutionResult(task.id, TaskStatus.FAILED, error=f"missing input for {task.target}")
    task.transition(TaskStatus.READY)
    task.transition(TaskStatus.RUNNING)

    last_error = None
    for attempt in range(task.retries + 1):
        try:
            coro = fn(ctx)
            output = await asyncio.wait_for(coro, task.timeout) if task.timeout else await coro
            task.mark_duration()
            task.transition(TaskStatus.COMPLETED)
            sources = _sources_of(output)
            logger.info(
                "exec task=%s type=%s status=completed duration_ms=%s attempts=%d "
                "request_id=%s conversation_id=%s sources=%d",
                task.id, task.type.value, task.duration_ms, attempt + 1,
                getattr(ctx, "request_id", ""), getattr(ctx, "conversation_id", ""), len(sources),
            )
            return ExecutionResult(task.id, TaskStatus.COMPLETED, output=output, sources=sources,
                                   metadata={"duration_ms": task.duration_ms, "attempts": attempt + 1})
        except asyncio.CancelledError:
            task.mark_duration()
            if task.status == TaskStatus.RUNNING:
                task.transition(TaskStatus.CANCELLED)
            logger.info("exec task=%s status=cancelled duration_ms=%s request_id=%s conversation_id=%s",
                        task.id, task.duration_ms, getattr(ctx, "request_id", ""),
                        getattr(ctx, "conversation_id", ""))
            raise
        except Exception as exc:
            last_error = str(exc) or exc.__class__.__name__
            logger.warning("exec task=%s attempt=%d failed: %s request_id=%s conversation_id=%s",
                           task.id, attempt + 1, last_error,
                           getattr(ctx, "request_id", ""), getattr(ctx, "conversation_id", ""))

    task.mark_duration()
    task.transition(TaskStatus.FAILED)
    return ExecutionResult(task.id, TaskStatus.FAILED, error=last_error,
                           metadata={"duration_ms": task.duration_ms, "attempts": task.retries + 1})


def _collect(ctx, result: ExecutionResult) -> None:
    if result.output is not None:
        ctx.results.append(result.output)
    collected = getattr(ctx, "execution_results", None)
    if collected is None:
        collected = []
        ctx.execution_results = collected
    collected.append(result)


async def run(plan, ctx) -> AsyncGenerator[ModelEvent, None]:
    """Execute a plan's tasks in order, yielding the original status events.

    Independent vision + web-tool steps run concurrently (one local runtime start + one network
    round trip); everything else is sequential, preserving the status event order and the
    result order the prompt builder expects.
    """
    ctx.results = []
    tasks = build_tasks(plan, ctx)
    logger.info(
        "exec plan request_id=%s conversation_id=%s processing_class=%s steps=%s",
        getattr(ctx, "request_id", ""), getattr(ctx, "conversation_id", ""),
        getattr(plan, "processing_class", ""), [t.id for t in tasks],
    )

    i = 0
    while i < len(tasks):
        task = tasks[i]
        if (task.target == "vision" and i + 1 < len(tasks)
                and tasks[i + 1].target in ("web_search", "url_fetch")):
            other = tasks[i + 1]
            yield ModelEvent.status(task.stage, task.message)
            yield ModelEvent.status(other.stage, other.message)
            ctx.vision_mode = getattr(plan, "vision_mode", "direct")
            res_a, res_b = await asyncio.gather(run_task(task, ctx), run_task(other, ctx))
            _collect(ctx, res_a)
            _collect(ctx, res_b)
            i += 2
            continue

        yield ModelEvent.status(task.stage, task.message)
        if task.target == "vision":
            ctx.vision_mode = getattr(plan, "vision_mode", "direct")
        _collect(ctx, await run_task(task, ctx))
        i += 1
