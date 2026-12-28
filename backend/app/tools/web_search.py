"""web_search tool — web search results (page text enriched) into a SearchResult."""
from __future__ import annotations

import logging
from datetime import date

from app.capabilities.base import CapabilityContext, get_user_api_key
from app.capabilities.results import SearchResult
from app.search.base import SearchError, SearchRequest
from app.search.query import clean_query as _clean_query
from app.search.query import finalize_query
from app.search.query import sanitize_query as _sanitize_query

logger = logging.getLogger(__name__)


# The rewrite prompt is deliberately terse. It runs on every search, before the search, so its
# output is capped hard (48 tokens) — anything longer is the model explaining itself, which
# sanitize_query then throws away.
REWRITE_INSTRUCTION = (
    "Rewrite the user's message as a web search query. "
    "Reply with the query only: no quotes, no explanation, no trailing punctuation. "
    "Keep names, versions and numbers exactly as written. "
    "If the message is already a good query, repeat it unchanged."
)


def _prior_turns(ctx: CapabilityContext) -> list[dict]:
    """Recent conversation turns before the current message (for resolving follow-ups)."""
    try:
        from app.memory import get_conversation_messages
        cid = getattr(ctx, "conversation_id", "")
        if not cid:
            return []
        msgs = get_conversation_messages(cid, getattr(ctx, "user_id", 0)) or []
        current = (ctx.chat_request.message or "").strip() if ctx.chat_request else ""
        if msgs and msgs[-1].get("role") == "user" and (msgs[-1].get("content") or "").strip() == current:
            msgs = msgs[:-1]
        return msgs[-4:]
    except Exception:
        return []


async def _rewrite_query(ctx: CapabilityContext) -> str:
    """Ask the model for a search query instead of mining one out of the sentence.

    _clean_query can only strip stopwords, so it cannot resolve "what about the second one?" or
    reorder a comparison into something an index responds to. This is one small non-streaming
    generation on the user's own model, the same shape as vision._describe: it runs inside the
    capability, uses the provider already on the context, and returns "" on any failure.
    """
    message = (ctx.chat_request.message or "").strip() if ctx.chat_request else ""
    if not message or not ctx.provider or not ctx.model_id:
        return ""
    try:
        from app.providers.schemas import GenerateRequest
        user_content = f"Current message: {message[:1000]}"
        turns = _prior_turns(ctx)
        if turns:
            history = "\n".join(
                f"{m.get('role', 'user')}: {(m.get('content') or '')[:300]}" for m in turns
            )
            user_content = f"Earlier turns:\n{history}\n\n{user_content}"
        req = GenerateRequest(
            model=ctx.model_id,
            messages=[
                {"role": "system",
                 "content": f"{REWRITE_INSTRUCTION}\nCurrent date: {date.today().isoformat()}."},
                {"role": "user", "content": user_content},
            ],
            max_tokens=48,
            temperature=0.0,
            stream=False,
        )
        resp = await ctx.provider.generate(req)
        query = _sanitize_query(getattr(resp, "content", "") or "")
        if query:
            logger.info("Query rewrite: %r -> %r", message[:60], query[:60])
        return query
    except Exception as exc:
        # Never fatal: the caller falls back to keyword extraction.
        logger.warning("Query rewrite failed (%s); falling back to keyword extraction", exc)
        return ""


def _get_search_cx(user_id: int) -> str | None:
    """Read the user's stored Google Programmable Search Engine ID (cx)."""
    try:
        from app.database import get_db
        db = get_db()
        try:
            row = db.execute(
                "SELECT base_url FROM api_keys WHERE user_id = ? AND provider = ?",
                (user_id, "google_search"),
            ).fetchone()
            if row and row[0]:
                from app.security.encryption import decrypt_key
                return decrypt_key(row[0]) or None
        finally:
            db.close()
    except Exception:
        pass
    return None


def _get_search_config(user_id: int) -> tuple[str, str]:
    """Read the user's selected search engine + searxng URL (default duckduckgo)."""
    try:
        from app.database import get_db
        import json as _json
        db = get_db()
        try:
            row = db.execute(
                "SELECT settings_json FROM user_settings WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row and row[0]:
                prefs = _json.loads(row[0])
                engine = prefs.get("selectedSearchEngine", "duckduckgo") or "duckduckgo"
                searxng_url = prefs.get("searxngUrl", "") or ""
                return engine, searxng_url
        finally:
            db.close()
    except Exception:
        pass
    return "duckduckgo", ""


def _load_request(ctx: CapabilityContext) -> tuple[str, SearchRequest]:
    """Resolve the user's engine + credentials into one provider-agnostic SearchRequest."""
    engine, searxng_url = _get_search_config(ctx.user_id)
    req = SearchRequest(query="")
    if engine == "searxng":
        req.base_url = searxng_url or None
    elif engine in ("google_search", "perplexity"):
        from app.security.encryption import decrypt_key
        key = get_user_api_key(ctx.user_id, engine)
        req.api_key = decrypt_key(key) if key else None
        if engine == "google_search":
            req.cx = _get_search_cx(ctx.user_id) or None
    return engine, req


async def execute(ctx: CapabilityContext) -> SearchResult:
    """Run the configured search provider and return its results."""
    tool_input = (getattr(ctx, "tool_inputs", None) or {}).get("web_search") or {}
    message = (tool_input.get("query")
               or (ctx.chat_request.message if ctx.chat_request else "") or "").strip()
    if not message:
        return SearchResult()
    # Model-written query first; keyword extraction is the fallback, not the default.
    rewritten = await _rewrite_query(ctx)
    if not rewritten:
        logger.info("Query rewrite unavailable for %s; using keyword extraction",
                    ctx.model_id or "unknown model")
    query = finalize_query(rewritten) or _clean_query(message)
    if not query:
        return SearchResult()
    ctx.search_query = query
    engine, req = _load_request(ctx)
    req.query = query
    from app.search import get_search_provider
    from app.search.fetch import enrich
    from app.search.normalize import normalize_results
    search_provider = get_search_provider(engine)  # distinct from the LLM provider
    ctx.search_provider = search_provider.name
    try:
        results = await search_provider.search(req)
    except SearchError as exc:
        # Surface as an exception so the execution engine retries and reports a real failure.
        logger.warning("Web search (%s) failed: %s", search_provider.name, exc)
        raise RuntimeError(f"web search failed ({search_provider.name}): {exc}") from exc
    results = normalize_results(results, limit=5)
    if results:
        # Read the pages, not just the snippets — providers return ~150 chars of teaser, which
        # is not enough for the model to answer from. Failures leave `.content` empty.
        results = await enrich(results, limit=3)
        logger.info("Web search (%s) returned %d results (%d with page text) for: %s...",
                    search_provider.name, len(results),
                    sum(1 for r in results if r.content), query[:60])
        return SearchResult(items=[{"title": r.title, "url": r.url,
                                    "snippet": r.snippet, "content": r.content}
                                   for r in results], query=query,
                            provider=search_provider.name)
    logger.warning("Web search (%s) returned 0 results for: %s...", search_provider.name, query[:60])
    return SearchResult(query=query, provider=search_provider.name)
