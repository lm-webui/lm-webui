"""Tool Router — selects external tools (web search, URL fetch, video) for a request.

Owns external routing; Smart-Modality (`app.modality`) only routes internal capabilities.
Deterministic, and disabled tools are never returned.
"""
from __future__ import annotations

from .base import ToolRequest
from .registry import is_enabled
from .url_fetch import find_url


def route(*, message: str = "", web_search: bool = False, live: bool = False) -> list[ToolRequest]:
    """Route a request to external tools.

    - YouTube URL → video tool.
    - Explicit non-video URL → url_fetch tool.
    - Live/current-data cue with the user's web-search toggle → web_search tool
      (the toggle is authoritative in both directions; never searches when an explicit URL
      already supplies the content).
    """
    msg = message or ""
    requests: list[ToolRequest] = []

    from app.modality.intent_classifier import YOUTUBE_RE
    has_video = bool(YOUTUBE_RE.search(msg))
    url = None if has_video else find_url(msg)

    if has_video:
        if is_enabled("video"):
            requests.append(ToolRequest("video", {"url": msg}))
    elif url:
        if is_enabled("url_fetch"):
            requests.append(ToolRequest("url_fetch", {"url": url}))

    if not url and live and web_search and is_enabled("web_search"):
        requests.append(ToolRequest("web_search", {"query": msg}))
    return requests
