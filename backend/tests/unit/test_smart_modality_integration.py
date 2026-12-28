"""End-to-end orchestrator integration tests for Smart-Modality 2.0.

Runs `OrchestratorController.process_request` with every external dependency mocked (no DB, no
network, no provider): planner → Tool Router → execution engine → sources/composer → stream.
"""
import asyncio
from types import SimpleNamespace

import pytest

from app.capabilities.results import SearchResult, VisionResult
from app.chat.events import ModelEvent
from app.chat.schemas import ChatRequest
from app.execution import registry as exec_registry
from app.memory import MemoryContext
from app.orchestrator import controller as ctrl
from app.orchestrator.controller import OrchestratorController


class _NoDB:
    def execute(self, *a, **k):
        raise RuntimeError("no db in tests")

    def close(self):
        pass


class FakeProvider:
    id = "openai"

    def __init__(self):
        self.requests = []

    async def stream(self, req):
        self.requests.append(req)
        yield ModelEvent.token("hello ")
        yield ModelEvent.token("world")
        yield ModelEvent.done()


@pytest.fixture
def harness(monkeypatch):
    saved = []
    provider = FakeProvider()
    monkeypatch.setattr(ctrl, "ensure_conversation_exists", lambda cid, uid: cid or "conv-1")
    monkeypatch.setattr(ctrl, "save_message", lambda *a, **k: saved.append((a, k)) or "msg-1")
    monkeypatch.setattr(ctrl, "get_conversation_messages", lambda *a, **k: [])
    monkeypatch.setattr(ctrl, "should_summarize", lambda *a, **k: False)
    monkeypatch.setattr(ctrl, "record_usage", lambda *a, **k: None)
    monkeypatch.setattr(ctrl, "get_db", lambda: _NoDB())
    monkeypatch.setattr(ctrl, "ProviderFactory",
                        SimpleNamespace(get_provider=lambda *a, **k: provider))
    monkeypatch.setattr("app.memory.assemble", lambda *a, **k: MemoryContext())
    monkeypatch.setattr("app.capabilities.base.get_user_api_key", lambda *a, **k: None)
    return SimpleNamespace(saved=saved, provider=provider)


def _ask(message, **kw):
    req = ChatRequest(
        sessionId=f"sess-{id(kw)}-{message[:8]}",
        message=message,
        model="gpt-4.1-mini",
        provider="openai",
        **kw,
    )
    async def go():
        return [ev async for ev in OrchestratorController().process_request(req, 1, "conv-1")]
    return asyncio.run(go())


def _sources(events):
    return next(ev.data for ev in events if ev.type == "sources")


def _full_text(events):
    return "".join(ev.content or "" for ev in events if ev.type == "token")


class TestPlainChat:
    def test_event_flow_and_no_status(self, harness):
        events = _ask("Hello, how are you?")
        types = [ev.type for ev in events]
        assert types[0] == "metadata"          # conversation id
        assert "typing" in types and types.index("typing") < types.index("sources")
        assert "status" not in types
        assert _full_text(events) == "hello world"
        assert types[-1] == "complete"
        assert types.count("complete") == 1  # provider's done is not forwarded twice
        # generation metadata emitted after streaming
        gens = [ev for ev in events if ev.type == "metadata" and ev.data and "generation" in ev.data]
        assert gens and gens[0].data["generation"]["output_tokens"] > 0

    def test_memory_flag_reflects_injected_summary(self, harness, monkeypatch):
        monkeypatch.setattr(
            "app.memory.assemble",
            lambda *a, **k: MemoryContext(summary="Earlier discussion about cats."),
        )
        events = _ask("what did we say about cats?")
        assert _sources(events)["context_used"]["memory"] is True
        prompt = "\n".join(m.get("content", "") for m in harness.provider.requests[0].messages)
        assert "Earlier discussion about cats." in prompt


class TestWebSearch:
    def test_toggle_on_routes_search_into_prompt_and_sources(self, harness, monkeypatch):
        async def fake_search(ctx):
            return SearchResult(
                items=[{"title": "Python 3.13", "url": "https://python.org/313",
                        "snippet": "what's new", "content": "full page text"}],
                query="latest news python 3.13", provider="duckduckgo")

        monkeypatch.setitem(exec_registry._EXECUTORS, "web_search", fake_search)
        events = _ask("what is the latest news about python 3.13?", webSearch=True)
        stages = [ev.data["stage"] for ev in events if ev.type == "status"]
        assert stages == ["search"]
        src = _sources(events)
        assert src["context_used"]["web_search"] is True
        assert src["search_query"] == "latest news python 3.13"
        assert src["search_provider"] == "duckduckgo"
        assert src["sources"][0]["source"] == "https://python.org/313"
        prompt = "\n".join(m.get("content", "") for m in harness.provider.requests[0].messages)
        assert "full page text" in prompt

    def test_toggle_off_does_not_search(self, harness, monkeypatch):
        async def fail_if_called(ctx):
            raise AssertionError("search must not run with the toggle off")
        monkeypatch.setitem(exec_registry._EXECUTORS, "web_search", fail_if_called)
        events = _ask("what is the latest news about python 3.13?", webSearch=False)
        assert "status" not in [ev.type for ev in events]
        assert _sources(events)["context_used"]["web_search"] is False

    def test_disabled_tool_is_not_invoked(self, harness, monkeypatch):
        async def fail_if_called(ctx):
            raise AssertionError("disabled tool must never run")
        monkeypatch.setitem(exec_registry._EXECUTORS, "web_search", fail_if_called)
        monkeypatch.setattr("app.tools.router.is_enabled", lambda tool_id: False)
        events = _ask("what is the latest news about python 3.13?", webSearch=True)
        assert "status" not in [ev.type for ev in events]


class TestUrlFetch:
    def test_explicit_url_routes_url_fetch(self, harness, monkeypatch):
        url = "https://example.com/article"

        async def fake_fetch(ctx):
            return SearchResult(items=[{"title": url, "url": url, "snippet": "",
                                        "content": "article body"}],
                                query=url, provider="url_fetch")

        monkeypatch.setitem(exec_registry._EXECUTORS, "url_fetch", fake_fetch)
        events = _ask(f"analyze this article {url}")
        stages = [ev.data["stage"] for ev in events if ev.type == "status"]
        assert stages == ["url_fetch"]
        src = _sources(events)
        assert src["sources"][0]["source"] == url
        assert src["sources"][0]["type"] == "url"
        assert src["sources"][0]["provider"] == "url_fetch"
        assert src["search_provider"] == ""          # url_fetch is not a web-search provider
        assert src["context_used"]["web_search"] is False
        prompt = "\n".join(m.get("content", "") for m in harness.provider.requests[0].messages)
        assert "article body" in prompt

    def test_failed_url_fetch_reports_notice(self, harness, monkeypatch):
        async def empty_fetch(ctx):
            return SearchResult()

        monkeypatch.setitem(exec_registry._EXECUTORS, "url_fetch", empty_fetch)
        events = _ask("read https://example.com/missing")
        assert _full_text(events) == "hello world"
        src = _sources(events)
        assert src["sources"] == []
        assert [n["kind"] for n in src["notices"]] == ["url_fetch_failed"]


class TestVision:
    def test_not_ready_emits_notice_then_answers(self, harness, monkeypatch):
        async def fake_vision(ctx):
            ctx.images = ["data:image/png;base64,AAAA"]
            ctx.vision_ready = False
            return VisionResult(images=ctx.images, ready=False)

        monkeypatch.setitem(exec_registry._EXECUTORS, "vision", fake_vision)
        ref = {"filename": "photo.png", "type": "image", "mime": "image/png"}
        events = _ask("what's in this image?", file_references=[ref])
        stages = [ev.data["stage"] for ev in events if ev.type == "status"]
        assert stages == ["vision"]
        assert _full_text(events) == "hello world"
        notices = _sources(events)["notices"]
        assert [n["kind"] for n in notices] == ["vision_unavailable"]
        assert "Vision isn't ready" in notices[0]["message"]


class TestImageGeneration:
    def test_diffusion_yields_image_event_and_skips_stream(self, harness, monkeypatch):
        from app.capabilities.results import ImageGenResult

        async def fake_image_gen(ctx):
            return ImageGenResult(image_url="http://img/cat.png", provider="openai",
                                  model="gpt-image-1")

        monkeypatch.setattr("app.capabilities.image_gen.execute", fake_image_gen)
        events = _ask("generate an image of a cat")
        types = [ev.type for ev in events]
        assert "image" in types
        img = next(ev for ev in events if ev.type == "image")
        assert img.data["image_url"] == "http://img/cat.png"
        assert types[-1] == "complete"
        assert harness.provider.requests == []       # chat provider never streamed
        saved_assistant = [k for a, k in harness.saved if a[2] == "assistant"]
        assert saved_assistant and saved_assistant[-1]["metadata"]["generatedImageUrl"] == "http://img/cat.png"


class TestVideoTranscript:
    def test_video_transcript_reaches_chat_and_sources(self, harness, monkeypatch):
        from app.capabilities.results import TranscriptResult

        async def fake_video(ctx):
            ctx.transcript = "hello from the video"
            ctx.transcript_title = "Demo Video"
            ctx.transcript_url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
            return TranscriptResult(text=ctx.transcript, title=ctx.transcript_title,
                                    url=ctx.transcript_url)

        monkeypatch.setitem(exec_registry._EXECUTORS, "video", fake_video)
        events = _ask("summarize https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        stages = [ev.data["stage"] for ev in events if ev.type == "status"]
        assert stages == ["transcribe"]
        src = _sources(events)
        assert src["context_used"]["audio"] is True
        assert src["sources"][0]["type"] == "transcript"
        assert src["sources"][0]["source"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        msgs = harness.provider.requests[0].messages
        assert msgs[0]["role"] == "system"
        assert "hello from the video" in msgs[0]["content"]
        assert sum(1 for m in msgs if m["role"] == "system") == 1

    def test_video_without_transcript_reports_limitation(self, harness, monkeypatch):
        from app.capabilities.results import TranscriptResult

        async def empty_video(ctx):
            return TranscriptResult()

        monkeypatch.setitem(exec_registry._EXECUTORS, "video", empty_video)
        events = _ask("summarize https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        stages = [ev.data["stage"] for ev in events if ev.type == "status"]
        assert stages == ["transcribe"]
        assert _full_text(events) == "hello world"
        src = _sources(events)
        assert src["context_used"]["audio"] is False
        assert [n["kind"] for n in src["notices"]] == ["video_unavailable"]


class TestComposition:
    def test_rag_plus_web_search_plus_chat(self, harness, monkeypatch):
        from app.capabilities.results import RetrievalResult

        async def fake_retrieve(ctx):
            return RetrievalResult(chunks=["Revenue grew 20 percent year over year."])

        async def fake_search(ctx):
            return SearchResult(items=[{"title": "Market news", "url": "https://news.example/x",
                                        "snippet": "market up", "content": "market story"}],
                                query="latest news report", provider="duckduckgo")

        monkeypatch.setitem(exec_registry._EXECUTORS, "file_context", fake_retrieve)
        monkeypatch.setitem(exec_registry._EXECUTORS, "retrieve", fake_retrieve)
        monkeypatch.setitem(exec_registry._EXECUTORS, "latent_retrieve", fake_retrieve)
        monkeypatch.setitem(exec_registry._EXECUTORS, "web_search", fake_search)
        ref = {"filename": "report.pdf", "type": "file", "mime": "application/pdf"}
        events = _ask("what is the latest news about my report?", file_references=[ref],
                      webSearch=True)
        stages = [ev.data["stage"] for ev in events if ev.type == "status"]
        assert "search" in stages
        src = _sources(events)
        assert src["context_used"]["rag"] is True
        assert src["context_used"]["web_search"] is True
        web_rows = [r for r in src["sources"] if r["type"] == "web"]
        assert web_rows and web_rows[0]["index"] == 3       # 2 document chunks numbered before it
        prompt = "\n".join(m.get("content", "") for m in harness.provider.requests[0].messages)
        assert "Revenue grew 20 percent" in prompt
        assert "[3] Market news (https://news.example/x)" in prompt
        assert "market story" in prompt

    def test_vision_plus_web_search_plus_chat(self, harness, monkeypatch):
        async def fake_vision(ctx):
            ctx.images = ["data:image/png;base64,AAAA"]
            ctx.vision_ready = True
            ctx.vision_provider = ctx.provider
            ctx.vision_model = "vl-model"
            return VisionResult(images=ctx.images, ready=True, text="a red car")

        async def fake_search(ctx):
            return SearchResult(items=[{"title": "Car news", "url": "https://cars.example/x",
                                        "snippet": "new model", "content": "car story"}],
                                query="latest news image", provider="duckduckgo")

        monkeypatch.setitem(exec_registry._EXECUTORS, "vision", fake_vision)
        monkeypatch.setitem(exec_registry._EXECUTORS, "web_search", fake_search)
        ref = {"filename": "photo.png", "type": "image", "mime": "image/png"}
        events = _ask("what is the latest news about this image?", file_references=[ref],
                      webSearch=True)
        stages = [ev.data["stage"] for ev in events if ev.type == "status"]
        assert stages == ["vision", "search"]
        src = _sources(events)
        assert src["context_used"]["vision"] is True
        assert src["context_used"]["web_search"] is True
        prompt = "\n".join(m.get("content", "") for m in harness.provider.requests[0].messages)
        assert "car story" in prompt


class TestPartialFailure:
    def test_search_failure_retries_once_then_reports_notice(self, harness, monkeypatch):
        calls = []

        async def boom(ctx):
            calls.append(1)
            raise RuntimeError("web search failed (duckduckgo): down")

        monkeypatch.setitem(exec_registry._EXECUTORS, "web_search", boom)
        events = _ask("what is the latest news about python 3.13?", webSearch=True)
        stages = [ev.data["stage"] for ev in events if ev.type == "status"]
        assert stages == ["search"]
        assert len(calls) == 2                       # initial attempt + 1 retry
        assert _full_text(events) == "hello world"   # no warning text injected into the answer
        src = _sources(events)
        assert src["context_used"]["web_search"] is False
        assert src["sources"] == []
        assert [n["kind"] for n in src["notices"]] == ["search_failed"]
        assert "after retry" in src["notices"][0]["message"]

    def test_empty_search_reports_notice(self, harness, monkeypatch):
        async def nothing(ctx):
            ctx.search_query = "python 3.13 news"
            return SearchResult(query=ctx.search_query, provider="duckduckgo")

        monkeypatch.setitem(exec_registry._EXECUTORS, "web_search", nothing)
        events = _ask("what is the latest news about python 3.13?", webSearch=True)
        notices = _sources(events)["notices"]
        assert [n["kind"] for n in notices] == ["search_empty"]
        assert "python 3.13 news" in notices[0]["message"]
