"""Build the structured `sources` ModelEvent from collected capability/tool results.

Kept out of the orchestrator so provenance (citations, context badges, retrieved images) has one
home, independent of the request flow.
"""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlparse

from app.chat.events import ModelEvent


def build_sources_event(ctx) -> ModelEvent:
    """Flatten collected capability results into a structured `sources` ModelEvent.

    The client uses this to render citations, the Sources panel, context badges, and the
    retrieved-image strip.
    """
    from app.capabilities.results import MultimodalResult, RetrievalResult, SearchResult, VisionResult

    # "memory" is the one flag no capability sets: it reports whether a conversation summary was
    # injected into the prompt, which the prompt builder records in ctx.context_info.
    context_used = {"memory": bool(getattr(ctx, "context_info", {}).get("memory")),
                    "rag": False, "vision": False, "web_search": False, "audio": False}
    sources: list[dict] = []
    retrieved_images: list[str] = []
    search_query = ""
    search_provider = ""
    retrieved_at = ""

    for r in (ctx.results or []):
        if isinstance(r, RetrievalResult) and r.chunks:
            context_used["rag"] = True
            for chunk in r.chunks[:10]:
                first = (chunk or "").split("\n")[0]
                sources.append({"title": first or "Document", "type": "document",
                                "snippet": chunk, "source": first})
        elif isinstance(r, MultimodalResult) and (r.text_chunks or r.image_refs):
            context_used["rag"] = True
            for chunk in (r.text_chunks or [])[:10]:
                first = (chunk or "").split("\n")[0]
                sources.append({"title": first or "Context", "type": "document",
                                "snippet": chunk, "source": first})
            for ref in (r.image_refs or []):
                path = ref.get("media_path") or ref.get("file_id")
                if path:
                    retrieved_images.append(path)
                sources.append({"title": ref.get("caption") or path or "Image", "type": "image",
                                "snippet": ref.get("caption") or "", "source": path or ""})
        elif isinstance(r, SearchResult) and r.items:
            is_fetch = r.provider == "url_fetch"
            if not is_fetch:
                context_used["web_search"] = True
                # First non-fetch result owns the query/provider metadata (never last-writer-wins).
                if not search_query:
                    search_query = r.query
                    search_provider = r.provider
            if not retrieved_at:
                retrieved_at = datetime.now(timezone.utc).isoformat()
            base = 0
            if not is_fetch:
                try:
                    base = int((getattr(ctx, "context_info", {}) or {}).get("search_index_offset", 0) or 0)
                except (TypeError, ValueError):
                    base = 0
            for i, it in enumerate(r.items[:10], 1 + base):
                url = it.get("url") or ""
                title = it.get("title") or url or "Web result"
                text = it.get("snippet") or (it.get("content") or "" if is_fetch else "")
                row = {"title": title, "type": "url" if is_fetch else "web",
                       "snippet": text[:500], "source": url,
                       "domain": urlparse(url).netloc.removeprefix("www."),
                       "provider": r.provider or ("url_fetch" if is_fetch else search_provider),
                       "retrieved_at": retrieved_at,
                       "published_at": it.get("published_at") or it.get("date")}
                if not is_fetch:
                    # Rank within the search result — [n] in the answer maps to this row.
                    row["index"] = i
                sources.append(row)
        elif isinstance(r, VisionResult) and getattr(r, "ready", False):
            context_used["vision"] = True
            if r.text:
                sources.append({"title": "Image description", "type": "vision", "snippet": r.text, "source": ""})

    transcript = getattr(ctx, "transcript", "")
    if transcript:
        context_used["audio"] = True
        sources.append({
            "title": getattr(ctx, "transcript_title", "") or "Video transcript",
            "type": "transcript",
            "snippet": transcript,
            "source": getattr(ctx, "transcript_url", "") or "",
        })

    return ModelEvent.sources({
        "context_used": context_used,
        "sources": sources,
        "retrieved_images": retrieved_images,
        "search_query": search_query,
        "search_provider": search_provider,
        "retrieved_at": retrieved_at,
        "notices": list(getattr(ctx, "notices", None) or []),
    })
