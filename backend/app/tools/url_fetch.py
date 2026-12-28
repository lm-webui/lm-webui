"""url_fetch tool — read an explicit webpage URL into context (SSRF-guarded via search.fetch)."""
from __future__ import annotations

import asyncio
import logging
import re

from app.capabilities.base import CapabilityContext
from app.capabilities.results import SearchResult

logger = logging.getLogger(__name__)

URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_TRAILING = ").,;:!?]}'\""


def find_url(message: str) -> str | None:
    """First explicit non-video http(s) URL in the message, trailing punctuation stripped."""
    from app.modality.intent_classifier import YOUTUBE_RE
    for m in URL_RE.finditer(message or ""):
        url = m.group(0).rstrip(_TRAILING)
        if url and not YOUTUBE_RE.search(url):
            return url
    return None


async def execute(ctx: CapabilityContext) -> SearchResult:
    """Fetch the message's explicit URL as page text. Reuses _fetch (blocked_host guard,
    size/char caps); a failed fetch is reported with its original URL, never invented."""
    message = (ctx.chat_request.message or "") if ctx.chat_request else ""
    url = find_url(message)
    if not url:
        return SearchResult()
    try:
        from app.search.fetch import _fetch
        text = await asyncio.to_thread(_fetch, url)
    except Exception as exc:
        logger.warning("URL fetch failed (%s): %s", url, exc)
        text = ""
    if not text:
        logger.warning("URL fetch failed: %s", url)
        return SearchResult(
            items=[{"title": url, "url": url,
                    "snippet": f"Could not fetch content from {url}", "content": ""}],
            query=url, provider="url_fetch")
    return SearchResult(
        items=[{"title": url, "url": url, "snippet": "", "content": text}],
        query=url, provider="url_fetch")
