"""Tests for the unified execution engine (app.execution)."""
import asyncio
from types import SimpleNamespace

import pytest

from app.capabilities.base import CapabilityContext
from app.execution import registry as exec_registry
from app.execution.engine import run, run_task
from app.execution.task import ExecutionTask, TaskStatus, TaskType


def _ctx(message="hello"):
    req = SimpleNamespace(message=message, file_references=[])
    return CapabilityContext(chat_request=req, conversation_id="conv-1")


def _plan(**flags):
    base = dict(retrieve=False, latent_retrieve=False, file_context=False, vision=False,
                vision_mode="direct", search=False, url_fetch=False, transcribe=False,
                diffusion=False, processing_class="DIRECT",
                tool_inputs={"web_search": {"query": "x"}, "url_fetch": {"url": "https://example.com"},
                             "video": {"url": "https://youtu.be/dQw4w9WgXcQ"}})
    base.update(flags)
    return SimpleNamespace(**base)


def _collect_events(agen):
    async def go():
        return [ev async for ev in agen]
    return asyncio.run(go())


class TestLifecycle:
    def test_invalid_transition_raises(self):
        task = ExecutionTask(id="t", type=TaskType.MODALITY, target="x")
        with pytest.raises(ValueError):
            task.transition(TaskStatus.COMPLETED)

    def test_success(self, monkeypatch):
        async def fake(ctx):
            return "ok"
        monkeypatch.setitem(exec_registry._EXECUTORS, "t_ok", fake)
        task = ExecutionTask(id="t_ok", type=TaskType.MODALITY, target="t_ok")
        res = asyncio.run(run_task(task, _ctx()))
        assert res.status == TaskStatus.COMPLETED
        assert res.output == "ok"
        assert task.status == TaskStatus.COMPLETED
        assert task.duration_ms is not None

    def test_missing_executor_fails(self):
        task = ExecutionTask(id="t", type=TaskType.MODALITY, target="does_not_exist")
        res = asyncio.run(run_task(task, _ctx()))
        assert res.status == TaskStatus.FAILED
        assert "does_not_exist" in (res.error or "")

    def test_tool_task_without_input_fails_validation(self, monkeypatch):
        called = []

        async def fake(ctx):
            called.append(1)
            return "ok"
        monkeypatch.setitem(exec_registry._EXECUTORS, "t_tool", fake)
        task = ExecutionTask(id="t_tool", type=TaskType.TOOL, target="t_tool")
        res = asyncio.run(run_task(task, _ctx()))
        assert res.status == TaskStatus.FAILED
        assert "missing input" in (res.error or "")
        assert task.status == TaskStatus.FAILED
        assert called == []

    def test_failure_retries_then_fails(self, monkeypatch):
        calls = []

        async def boom(ctx):
            calls.append(1)
            raise RuntimeError("boom")
        monkeypatch.setitem(exec_registry._EXECUTORS, "t_boom", boom)
        task = ExecutionTask(id="t_boom", type=TaskType.MODALITY, target="t_boom", retries=1)
        res = asyncio.run(run_task(task, _ctx()))
        assert res.status == TaskStatus.FAILED
        assert res.error == "boom"
        assert len(calls) == 2
        assert res.metadata["attempts"] == 2

    def test_timeout_fails(self, monkeypatch):
        async def slow(ctx):
            await asyncio.sleep(1)
            return "late"
        monkeypatch.setitem(exec_registry._EXECUTORS, "t_slow", slow)
        task = ExecutionTask(id="t_slow", type=TaskType.TOOL, target="t_slow", input={"q": "x"},
                             timeout=0.05)
        res = asyncio.run(run_task(task, _ctx()))
        assert res.status == TaskStatus.FAILED
        assert res.error == "TimeoutError"

    def test_cancellation_marks_task_cancelled(self, monkeypatch):
        started = asyncio.Event()

        async def sleeper(ctx):
            started.set()
            await asyncio.sleep(5)
        monkeypatch.setitem(exec_registry._EXECUTORS, "t_sleep", sleeper)

        async def go():
            task = ExecutionTask(id="t_sleep", type=TaskType.MODALITY, target="t_sleep")
            t = asyncio.create_task(run_task(task, _ctx()))
            await started.wait()
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t
            return task.status

        assert asyncio.run(go()) == TaskStatus.CANCELLED


class TestEngineRun:
    def test_sequential_order_and_status_events(self, monkeypatch):
        order = []

        async def first(ctx):
            order.append("retrieve")
            return "r1"

        async def second(ctx):
            order.append("latent_retrieve")
            return "r2"

        monkeypatch.setitem(exec_registry._EXECUTORS, "retrieve", first)
        monkeypatch.setitem(exec_registry._EXECUTORS, "latent_retrieve", second)
        ctx = _ctx()
        events = _collect_events(run(_plan(retrieve=True, latent_retrieve=True), ctx))
        assert [(e.data["stage"], e.data["message"]) for e in events] == [
            ("retrieve", "Retrieving documents…"),
            ("retrieve", "Retrieving documents…"),
        ]
        assert order == ["retrieve", "latent_retrieve"]
        assert ctx.results == ["r1", "r2"]

    def test_failure_does_not_block_remaining_steps(self, monkeypatch):
        async def boom(ctx):
            raise RuntimeError("down")

        async def ok(ctx):
            return "still here"

        monkeypatch.setitem(exec_registry._EXECUTORS, "retrieve", boom)
        monkeypatch.setitem(exec_registry._EXECUTORS, "latent_retrieve", ok)
        ctx = _ctx()
        _collect_events(run(_plan(retrieve=True, latent_retrieve=True), ctx))
        assert ctx.results == ["still here"]
        failed = [r for r in ctx.execution_results if r.error]
        assert failed and failed[0].error == "down"

    def test_independent_vision_and_search_run_concurrently(self, monkeypatch):
        state = {"active": 0, "max": 0}

        async def tracked(ctx):
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
            await asyncio.sleep(0.05)
            state["active"] -= 1
            return "done"

        monkeypatch.setitem(exec_registry._EXECUTORS, "vision", tracked)
        monkeypatch.setitem(exec_registry._EXECUTORS, "web_search", tracked)
        ctx = _ctx()
        events = _collect_events(run(_plan(vision=True, vision_mode="direct", search=True), ctx))
        assert [e.data["stage"] for e in events] == ["vision", "search"]
        assert state["max"] == 2
        assert ctx.results == ["done", "done"]

    def test_vision_mode_set_from_plan(self, monkeypatch):
        seen = {}

        async def vision(ctx):
            seen["mode"] = ctx.vision_mode
            return "v"

        monkeypatch.setitem(exec_registry._EXECUTORS, "vision", vision)
        _collect_events(run(_plan(vision=True, vision_mode="describe"), _ctx()))
        assert seen["mode"] == "describe"
