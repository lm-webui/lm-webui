"""Web-search result normalization + prompt-budget split (RAG and search never starve each other)."""
from unittest.mock import patch

from app.capabilities.prompt_builder import _MAX_SEARCH_ITEM_CHARS, build_messages
from app.capabilities.results import RetrievalResult, SearchResult
from app.memory import MemoryContext
from app.search.base import SearchResult as Row
from app.search.normalize import normalize_results


def test_normalize_dedupes_strips_tracking_and_drops_non_http():
    rows = [
        Row(title=" A &amp; <b>B</b> ", url="https://www.example.com/x?utm_source=t&id=1", snippet="s1"),
        Row(title="dup", url="https://example.com/x/?id=1&fbclid=z", snippet="s2"),
        Row(title="ftp", url="ftp://example.com/file"),
        Row(title="", url="", content="provider answer"),
        Row(title="", url="https://other.example/y"),
    ]
    out = normalize_results(rows, limit=5)
    assert [r.title for r in out] == ["A & B", "Web answer", "other.example"]
    assert out[0].url == "https://www.example.com/x?id=1"      # tracking params removed
    assert out[1].url == "" and out[1].content == "provider answer"
    assert out[2].title == "other.example"                      # domain fallback for empty title


def test_normalize_caps_per_domain_and_limit():
    rows = [Row(title=f"r{i}", url=f"https://same.example/{i}") for i in range(5)]
    rows.append(Row(title="other", url="https://other.example/a"))
    out = normalize_results(rows, limit=5)
    assert [r.url for r in out] == [
        "https://same.example/0", "https://same.example/1", "https://other.example/a",
    ]


def test_normalize_unwraps_ddg_redirect_and_truncates():
    long = "x" * 900
    rows = [Row(title="t" * 400, url="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fp", snippet=long)]
    out = normalize_results(rows, limit=5)
    assert out[0].url == "https://example.com/p"
    assert len(out[0].title) == 200
    assert len(out[0].snippet) == 500


def test_search_pool_isolated_from_rag_and_numbered_past_chunks():
    chunks = ["chunk " + "a" * 4000, "chunk two"]     # ~1000 tokens of RAG context
    items = [{"title": f"T{i}", "url": f"https://e.com/{i}", "content": "b" * 12000}
             for i in range(5)]
    info: dict = {}
    with patch("app.memory.assemble", return_value=MemoryContext()):
        messages = build_messages(
            "q", [RetrievalResult(chunks=chunks), SearchResult(items=items, query="q")],
            "c1", 1, info=info,
        )
    system = messages[0]["content"]
    assert "chunk two" in system and "[1] T0" not in system       # RAG kept, search not numbered 1
    assert "[3] T0 (https://e.com/0)" in system                   # 2 chunks -> search starts at 3
    assert "[7] T4 (https://e.com/4)" in system
    assert "…[truncated]" in system                               # per-item clip fired
    assert system.count("b" * (_MAX_SEARCH_ITEM_CHARS + 1)) == 0
    assert info["search_index_offset"] == 2
