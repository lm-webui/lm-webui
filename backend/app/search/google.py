"""Google Programmable Search Engine (Custom Search JSON API) provider.

Requires a Google Cloud API key and a Programmable Search Engine ID (cx).
Both may come per-user (paired via the UI) or fall back to env:
  GOOGLE_SEARCH_API_KEY   (Google Cloud API key)
  GOOGLE_SEARCH_CX        (Programmable Search Engine / "cx" ID)
"""
import asyncio
import os

import requests

from .base import SearchError, SearchProvider, SearchRequest, SearchResult
from .query import finalize_query

GOOGLE_API_KEY = os.getenv("GOOGLE_SEARCH_API_KEY", "")
GOOGLE_CX = os.getenv("GOOGLE_SEARCH_CX", "")
TIMEOUT = 10

_SEARCH_URL = "https://www.googleapis.com/customsearch/v1"


def _get(api_key: str, cx: str, query: str, num: int) -> requests.Response:
    """Blocking GET of the Custom Search API — callers wrap this in `asyncio.to_thread`."""
    return requests.get(
        _SEARCH_URL,
        params={"key": api_key, "cx": cx, "q": query.strip()[:200], "num": num},
        timeout=TIMEOUT,
    )


class GoogleSearchProvider(SearchProvider):
    name = "google_search"

    async def search(self, req: SearchRequest) -> list[SearchResult]:
        query = finalize_query(req.query)
        if not query:
            raise SearchError("google_search: empty query")
        api_key = req.api_key or GOOGLE_API_KEY
        cx = req.cx or GOOGLE_CX
        if not api_key or not cx:
            raise SearchError("google_search: API key / Search Engine ID (cx) not configured")

        try:
            resp = await asyncio.to_thread(_get, api_key, cx, query, req.limit)
        except Exception as exc:
            raise SearchError(f"google_search: connection error ({exc})") from exc
        if resp.status_code != 200:
            raise SearchError(f"google_search: returned status {resp.status_code}")
        try:
            data = resp.json() or {}
        except ValueError as exc:
            raise SearchError("google_search: returned non-JSON") from exc
        if not isinstance(data, dict):
            raise SearchError("google_search: unexpected response shape")

        results: list[SearchResult] = []
        for item in data.get("items") or []:
            url = item.get("link", "")
            title = (item.get("title") or "").strip()
            if not url or not title:
                continue
            results.append(SearchResult(title=title, url=url, snippet=(item.get("snippet") or "").strip()))
            if len(results) >= req.limit:
                break
        return results

    async def test(self, api_key: str | None = None, cx: str | None = None) -> tuple[bool, str]:
        """Verify the key works against the Custom Search API."""
        api_key = api_key or GOOGLE_API_KEY
        cx = cx or GOOGLE_CX
        if not api_key or not cx:
            return False, "No Google API key / CX configured"
        try:
            resp = await asyncio.to_thread(_get, api_key, cx, "test", 1)
        except Exception as exc:
            return False, f"Connection error: {exc}"
        if resp.status_code == 200:
            return True, "Google Search API key is valid"
        return False, f"Google Search API returned status {resp.status_code}"
