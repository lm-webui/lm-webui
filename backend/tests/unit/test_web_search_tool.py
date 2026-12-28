"""Direct tests for app.tools.web_search.execute — the real executor the integration tests mock."""
import asyncio
from types import SimpleNamespace

import pytest

from app.capabilities.base import CapabilityContext
from app.search.base import SearchError, SearchRequest, SearchResult


def _setup(monkeypatch, provider):
    import app.search
    import app.search.fetch as fetch
    import app.tools.web_search as ws

    seen: list[SearchRequest] = []

    class FakeProvider:
        name = "duckduckgo"

        async def search(self, req):
            seen.append(req)
            return await provider(req)

    async def no_enrich(results, limit=3):
        return results

    monkeypatch.setattr(ws, "_rewrite_query", lambda ctx: _async(""))
    monkeypatch.setattr(ws, "_get_search_config", lambda uid: ("duckduckgo", ""))
    monkeypatch.setattr(app.search, "get_search_provider", lambda engine: FakeProvider())
    monkeypatch.setattr(fetch, "enrich", no_enrich)
    ctx = CapabilityContext(
        chat_request=SimpleNamespace(message="raw message"),
        tool_inputs={"web_search": {"query": "router query"}},
    )
    return ws, ctx, seen


async def _async(value):
    return value


def test_router_input_query_wins_over_message(monkeypatch):
    async def rows(req):
        return [SearchResult(title="T", url="https://example.com/a?utm_source=x", snippet="s")]

    ws, ctx, seen = _setup(monkeypatch, rows)
    out = asyncio.run(ws.execute(ctx))
    assert [r.query for r in seen] == ["router query"]
    assert ctx.search_query == "router query"
    assert ctx.search_provider == "duckduckgo"
    assert out.query == "router query" and out.provider == "duckduckgo"
    assert out.items[0]["url"] == "https://example.com/a"     # normalized


def test_provider_search_error_becomes_runtime_error(monkeypatch):
    async def boom(req):
        raise SearchError("duckduckgo: returned status 503")

    ws, ctx, _ = _setup(monkeypatch, boom)
    with pytest.raises(RuntimeError, match=r"web search failed \(duckduckgo\): .*503"):
        asyncio.run(ws.execute(ctx))
