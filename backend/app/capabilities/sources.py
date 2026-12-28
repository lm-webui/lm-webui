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
            context_used["web_search"] = True
            search_query = r.query
            search_provider = r.provider
            retrieved_at = datetime.now(timezone.utc).isoformat()
            for it in r.items[:10]:
                url = it.get("url") or ""
                title = it.get("title") or url or "Web result"
                sources.append({"title": title, "type": "web", "snippet": it.get("snippet") or "", "source": url,
                                "domain": urlparse(url).netloc.removeprefix("www."),
                                "provider": search_provider, "retrieved_at": retrieved_at,
                                "published_at": it.get("published_at") or it.get("date")})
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
    })
