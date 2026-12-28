"""Search provider abstraction — pluggable web search backends.

Every provider takes the same `SearchRequest` and returns normalized-ready `SearchResult`
rows. Transport/config failures raise `SearchError` so the execution engine can retry and the
controller can report a real failure instead of a silent empty result.
"""
from dataclasses import dataclass


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    content: str = ""   # fetched page text; the prompt prefers it and falls back to the snippet


@dataclass
class SearchRequest:
    query: str
    limit: int = 5
    api_key: str | None = None   # google_search / perplexity
    cx: str | None = None        # google_search engine id
    base_url: str | None = None  # searxng instance


class SearchError(Exception):
    """A provider call failed (transport, missing config, bad response) — retryable."""


class SearchProvider:
    name: str = ""

    async def search(self, req: SearchRequest) -> list[SearchResult]:
        raise NotImplementedError
