"""Normalize/sanitize web search rows in one place — every provider's output passes through."""
from __future__ import annotations

import html
import re
from urllib.parse import parse_qsl, unquote, urlencode, urlparse, urlunparse

from .base import SearchResult

_TAG_RE = re.compile(r"<[^>]+>")
_TRACKING = ("utm_", "fbclid", "gclid", "mc_cid", "mc_eid", "igshid")
_MAX_TITLE = 200
_MAX_SNIPPET = 500
_MAX_PER_DOMAIN = 2


def _clean_text(text: str, limit: int) -> str:
    t = html.unescape(_TAG_RE.sub(" ", text or ""))
    t = " ".join(t.split())
    return t[:limit].rstrip()


def _canonical(url: str) -> tuple[str, str, str] | None:
    """(canonical_key, clean_url, domain) or None when the URL is unusable."""
    raw = html.unescape((url or "").strip())
    if not raw:
        return None
    # DuckDuckGo HTML responses wrap outbound links in /l/?uddg=<encoded>.
    if "uddg=" in raw and ("duckduckgo.com/l/" in raw or raw.startswith("/l/")):
        qs = dict(parse_qsl(urlparse(raw).query))
        raw = unquote(qs.get("uddg", "")) or raw
    try:
        p = urlparse(raw)
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not p.netloc:
        return None
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith(_TRACKING)]
    host = p.netloc.lower().removeprefix("www.")
    path = p.path.rstrip("/") or "/"
    clean = urlunparse((p.scheme, p.netloc, p.path,
                        "", urlencode(query), ""))
    key = f"{p.scheme}://{host}{path}?{urlencode(query)}"
    return key, clean, host


def normalize_results(rows: list[SearchResult], limit: int = 5) -> list[SearchResult]:
    """Dedupe by canonical URL, cap per domain, clean title/snippet, enforce limit."""
    seen: set[str] = set()
    per_domain: dict[str, int] = {}
    out: list[SearchResult] = []
    for r in rows or []:
        canon = _canonical(getattr(r, "url", ""))
        if not canon:
            # A URL-less row is only valid when the provider supplied its own text (Perplexity's
            # answer fallback); anything else with a bad URL is dropped.
            if not (r.url or "").strip() and (r.content or "").strip() and len(out) < limit:
                out.append(SearchResult(title=_clean_text(r.title, _MAX_TITLE) or "Web answer",
                                        url="", snippet=_clean_text(r.snippet, _MAX_SNIPPET),
                                        content=r.content.strip()))
            continue
        key, clean_url, domain = canon
        if key in seen or per_domain.get(domain, 0) >= _MAX_PER_DOMAIN:
            continue
        title = _clean_text(r.title, _MAX_TITLE) or domain
        if not title:
            continue
        seen.add(key)
        per_domain[domain] = per_domain.get(domain, 0) + 1
        out.append(SearchResult(
            title=title,
            url=clean_url,
            snippet=_clean_text(r.snippet, _MAX_SNIPPET),
            content=(r.content or "").strip(),
        ))
        if len(out) >= limit:
            break
    return out
