"""
Orchestrator Controller
Coordinates chat flow: Session → Context → Generation → Persistence.
"""
import logging
import asyncio
import time
from typing import AsyncGenerator
from app.providers.schemas import ModelEvent
from app.providers.factory import ProviderFactory
from app.database import get_db
from app.chat.schemas import ChatRequest
from app.chat.session_manager import get_chat_session_manager
from app.chat.service import (
    ensure_conversation_exists,
    save_message,
)
from app.memory import (
    generate_summary,
    get_conversation_messages,
    get_unsummarized_messages,
    should_summarize,
)
from app.services.usage_tracking import record_usage, estimate_tokens

logger = logging.getLogger(__name__)

# Conversations with a summarisation task in flight. Without this, a conversation that keeps
# crossing the token threshold spawns overlapping background summaries — each one a provider call.
_summarizing: set[str] = set()

# Follow-ups that plausibly reference previously attached files (vs. chit-chat like "thanks").
_FOLLOWUP_QUESTION = (
    r"(what|which|how|why|where|when|who|summar|explain|about|detail|refer|mention|"
    r"compare|point|section|more on|go deeper)"
)


def _is_followup_question(message: str) -> bool:
    """True if a follow-up message looks like it's asking about the conversation's files."""
    import re
    return message.rstrip().endswith("?") or bool(re.search(_FOLLOWUP_QUESTION, message, re.I))


# Sources provenance lives in its own module; kept under the old name for the controller flow.
from app.capabilities.sources import build_sources_event as _build_sources_event


class OrchestratorController:
    """
    Central controller for handling chat interactions.
    """

    def __init__(self):
        self.session_manager = get_chat_session_manager()

    async def process_request(self,
                            chat_request: ChatRequest,
                            user_id: int,
                            conversation_id: str) -> AsyncGenerator[ModelEvent, None]:
        """
        Process a chat request through the full pipeline.
        """
        logger.info(f"Orchestrator processing request: {chat_request.sessionId}")
        usage_started = time.monotonic()
        first_token_at = None

        # 1. Session & Conversation Management
        if not self.session_manager.start_streaming(chat_request.sessionId, chat_request.job_id):
            yield ModelEvent.error("Session already streaming")
            return

        provider = None
        try:
            # Ensure conversation exists
            actual_conversation_id = ensure_conversation_exists(
                conversation_id or chat_request.conversationId or chat_request.sessionId,
                user_id
            )

            # Yield metadata event with actual conversation ID
            yield ModelEvent.metadata({
                "conversation_id": actual_conversation_id,
                "session_id": chat_request.sessionId
            })

            # Save user message
            save_message(
                actual_conversation_id,
                user_id,
                "user",
                chat_request.message,
                {"attachments": chat_request.file_references} if chat_request.file_references else None,
                model=chat_request.model,
                provider=chat_request.provider
            )

            yield ModelEvent.typing()

            # 2. Provider Resolution (direct from request, no routing layer)
            provider_id = chat_request.provider
            model_id = chat_request.model

            # Check if user has a custom base URL stored (e.g. custom Ollama instance)
            base_url = None
            if provider_id in {"ollama", "strata"}:
                from app.security.encryption import decrypt_key
                db = get_db()
                row = db.execute(
                    "SELECT base_url FROM api_keys WHERE user_id = ? AND provider = ?",
                    (user_id, provider_id),
                ).fetchone()
                if row and row[0]:
                    try:
                        base_url = decrypt_key(row[0])
                    except Exception:
                        base_url = row[0]  # fallback: use raw value

            if provider_id == "custom_api":
                from app.providers.remote.openai_compat import OpenAICompatProvider
                from app.security.encryption import decrypt_key
                row = get_db().execute(
                    "SELECT base_url FROM api_keys WHERE user_id = ? AND provider = ?",
                    (user_id, "custom_api"),
                ).fetchone()
                if row and row[0]:
                    try:
                        base_url = decrypt_key(row[0])
                    except Exception:
                        base_url = row[0]
                provider = OpenAICompatProvider(
                    provider_id="custom_api",
                    name="Custom API",
                    api_base=base_url,
                    minimal_payload=True,
                ) if base_url else None
            else:
                provider = ProviderFactory.get_provider(provider_id or "", base_url=base_url) if base_url else ProviderFactory.get_provider(provider_id or "")
            if not provider:
                yield ModelEvent.error(f"Provider {provider_id} not available")
                yield ModelEvent.done()
                return
            # Debug: log provider api_base to catch key-vs-URL confusion
            api_base = getattr(provider, '_api_base', 'unknown')
            logger.info(f"Provider {provider_id} api_base: {api_base[:80] if api_base else 'None'}")

            # Follow-up: if this request carries no file refs, fall back to the conversation's
            # persisted attachments so a later vision/RAG question about a previously attached
            # file works without re-attaching.
            #
            # Gated: only on a question-like follow-up, and only the MOST RECENT attachment set
            # (not every attachment ever attached), so a plain "thanks"/"ok" doesn't re-run RAG
            # or vision against stale/unrelated files.
            _backfilled = False
            if not chat_request.file_references and actual_conversation_id:
                try:
                    msg = (chat_request.message or "").strip()
                    if not msg or not _is_followup_question(msg):
                        chat_request.file_references = []
                    else:
                        latest: list = []
                        for m in reversed(get_conversation_messages(actual_conversation_id, user_id) or []):
                            att = (m.get("metadata") or {}).get("attachments")
                            if isinstance(att, list) and att:
                                latest = att
                                break
                        if latest:
                            chat_request.file_references = latest
                            _backfilled = True
                except Exception:
                    pass  # fall back to no file refs

            # 3. Smart-Modality — plan which capabilities this request needs, then
            # execute the context-building capabilities (file-context/retrieve/search/vision).
            from app.modality import plan as modality_plan
            exec_plan = modality_plan(
                message=chat_request.message,
                file_references=chat_request.file_references,
                web_search=bool(chat_request.webSearch),
                image_mode=bool(getattr(chat_request, "isImageMode", False)),
                backfilled=_backfilled,
            )
            # Routing decision trace (no message content, no keys): what the planner chose and
            # which external tools the Tool Router enabled for this request.
            _steps = [n for n in ("file_context", "retrieve", "latent_retrieve", "vision",
                                  "url_fetch", "search", "transcribe", "diffusion")
                      if getattr(exec_plan, n, False)]
            _tools = [t for t, flag in (("web_search", exec_plan.search),
                                        ("url_fetch", getattr(exec_plan, "url_fetch", False)),
                                        ("video", getattr(exec_plan, "transcribe", False))) if flag]
            logger.info(
                "routing request=%s conversation_id=%s class=%s steps=%s tools=%s",
                getattr(chat_request, "job_id", None) or chat_request.sessionId,
                actual_conversation_id, exec_plan.processing_class, _steps, _tools,
            )

            from app.capabilities import CapabilityContext, execute_plan as run_capabilities
            ctx = CapabilityContext(
                chat_request=chat_request,
                user_id=user_id,
                provider_id=provider_id or "",
                model_id=model_id or "",
                provider=provider,
                conversation_id=actual_conversation_id,
            )
            ctx.request_id = getattr(chat_request, "job_id", None) or chat_request.sessionId
            # Mark refs as inherited so vision only gates backfilled images (rec-3), not this message's.
            ctx.backfilled_refs = chat_request.file_references is not None and _backfilled
            # execute_plan is an async generator — forward its live stage events.
            async for _ev in run_capabilities(exec_plan, ctx):
                yield _ev

            # User-facing notices ride in the sources event (rendered above the message, persisted
            # in metadata) instead of warning tokens injected into the answer text.
            notices = ctx.notices
            if exec_plan.vision and not getattr(ctx, "vision_ready", False) and getattr(ctx, "images", None):
                reason = getattr(ctx, "vision_error", "") or (
                    "no vision model installed — download a vision bundle (main GGUF + mmproj) and set it "
                    "as your default vision model in Settings → Inference."
                )
                notices.append({
                    "kind": "vision_unavailable",
                    "message": f"Vision isn't ready: {reason} Your message was answered without image analysis.",
                })

            # Video planned but no transcript came back (captions absent + ASR unavailable/empty):
            # say so instead of silently answering as if the video had been read.
            if getattr(exec_plan, "transcribe", False) and not getattr(ctx, "transcript", ""):
                notices.append({
                    "kind": "video_unavailable",
                    "message": ("Couldn't get a transcript for that video (no captions and speech-to-text "
                                "is unavailable or returned no text). Your message was answered without the "
                                "video content."),
                })

            # Web search planned but failed (after the engine's retry) or returned nothing: report
            # the concrete outcome rather than pretending a search informed the answer.
            if exec_plan.search:
                from app.capabilities.results import SearchResult
                from app.execution.task import TaskStatus
                by_id = {r.task_id: r for r in (getattr(ctx, "execution_results", None) or [])}
                search_run = by_id.get("web_search")
                provider_name = getattr(ctx, "search_provider", "") or "web search"
                if search_run is not None and search_run.status == TaskStatus.FAILED:
                    notices.append({
                        "kind": "search_failed",
                        "message": f"Web search failed after retry ({provider_name}). "
                                   "Answering without web results.",
                    })
                elif not any(isinstance(r, SearchResult) and r.items for r in (ctx.results or [])):
                    q = getattr(ctx, "search_query", "")
                    notices.append({
                        "kind": "search_empty",
                        "message": f"No web results for “{q}”." if q else "Web search returned no results.",
                    })

            # URL fetch planned but the page could not be read: say so instead of answering as if
            # the page had been read.
            if getattr(exec_plan, "url_fetch", False):
                from app.capabilities.results import SearchResult
                fetched = any(isinstance(r, SearchResult) and r.provider == "url_fetch" and r.items
                              for r in (ctx.results or []))
                if not fetched:
                    notices.append({
                        "kind": "url_fetch_failed",
                        "message": "Couldn't read that webpage. Your message was answered without its content.",
                    })

            # Load user inference preferences from DB
            try:
                db = get_db()
                row = db.execute(
                    "SELECT settings_json FROM user_settings WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
                if row and row[0]:
                    import json as _json
                    prefs = _json.loads(row[0])
                    ctx.system_prompt = prefs.get("systemPrompt", "")
                    ctx.temperature = prefs.get("temperature", 0.7)
                    ctx.max_tokens = prefs.get("max_tokens", prefs.get("maxTokens", 4000))
                    if prefs.get("topP") is not None:
                        ctx.top_p = prefs["topP"]
            except Exception:
                pass  # fall back to defaults

            # Check for project-level system prompt override (from conversation metadata)
            project_id = None
            try:
                db = get_db()
                row = db.execute(
                    "SELECT metadata FROM conversations WHERE id = ?",
                    (actual_conversation_id,),
                ).fetchone()
                if row and row[0]:
                    import json as _json2
                    project_id = _json2.loads(row[0]).get("project_id")
            except Exception:
                pass
            if project_id:
                try:
                    db = get_db()
                    proj = db.execute(
                        "SELECT system_prompt FROM projects WHERE id = ? AND user_id = ?",
                        (project_id, user_id),
                    ).fetchone()
                    if proj:
                        ctx.system_prompt = proj[0]
                except Exception:
                    pass  # fall back to global prompt

            # 4/5. Image-generation intent — invoke the shared image engine, yield the
            # result as an "image" event (chat renders it; Image Studio stays the owner).
            if exec_plan.diffusion:
                yield _build_sources_event(ctx)
                from app.capabilities.image_gen import execute as image_gen_execute
                gen = await image_gen_execute(ctx)
                if gen.image_url:
                    yield ModelEvent(type="image", data={"image_url": gen.image_url, "prompt": chat_request.message})
                    # persist the generated image reference as the assistant reply
                    save_message(
                        actual_conversation_id,
                        user_id,
                        "assistant",
                        f"Generated image: {chat_request.message[:80]}",
                        metadata={"generatedImageUrl": gen.image_url},
                        model=gen.model or model_id,
                        provider=gen.provider or provider_id,
                    )
                else:
                    yield ModelEvent.error("Image generation failed. Check your image provider.")
                yield ModelEvent.done()
                return

            # 4/5. Build messages + request via the chat capability, then stream.
            from app.capabilities import chat_execute
            from app.capabilities.base import get_user_api_key
            ctx.api_key = get_user_api_key(user_id, provider_id or "")
            provider_to_use, req = await chat_execute(ctx)

            # Build sources after prompt assembly so `context_used.memory` reflects whether a
            # conversation summary was actually injected. One payload for UI and persisted history.
            sources_event = _build_sources_event(ctx)
            sources_data = sources_event.data or {}
            yield sources_event

            response_content = ""
            try:
                async for event in provider_to_use.stream(req):
                    # typing/complete are emitted by this controller, not the provider.
                    if event.type in ("typing", "complete"):
                        continue
                    if event.type == "token" and event.content:
                        if first_token_at is None:
                            first_token_at = time.monotonic()
                        response_content += event.content
                    yield event
            except Exception as e:
                logger.error(f"Generation Error: {e}")
                yield ModelEvent.error(str(e))
                yield ModelEvent.done()
                return

            # 6. Save Assistant Response — record the ACTUAL generating provider/model
            # (in direct-vision mode the VL answers, not the request's selected LLM).
            if response_content:
                finished_at = time.monotonic()
                input_tokens = sum(estimate_tokens(str(m.get("content", ""))) for m in ctx.messages)
                output_tokens = estimate_tokens(response_content)
                generation = {
                    "duration_ms": int((finished_at - usage_started) * 1000),
                    "queue_wait_ms": 0,
                    "time_to_first_token_ms": int((first_token_at - usage_started) * 1000) if first_token_at else None,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "tokens_per_second": round(output_tokens / max(finished_at - (first_token_at or usage_started), 0.001), 2),
                    "context_limit": getattr(req, "context_window", None),
                    "status": "completed",
                }
                yield ModelEvent.metadata({"generation": generation, "runtime": getattr(provider_to_use, "id", provider_id)})
                save_message(
                    actual_conversation_id,
                    user_id,
                    "assistant",
                    response_content,
                    metadata={
                        "context_used": sources_data.get("context_used", {}),
                        "sources": sources_data.get("sources", []),
                        "retrieved_images": sources_data.get("retrieved_images", []),
                        "search_query": sources_data.get("search_query", ""),
                        "search_provider": sources_data.get("search_provider", ""),
                        "retrieved_at": sources_data.get("retrieved_at", ""),
                        "notices": sources_data.get("notices", []),
                        "generation": generation,
                    },
                    model=req.model,
                    provider=getattr(provider_to_use, "id", provider_id) or provider_id,
                )
                record_usage(
                    user_id=user_id,
                    event_type="chat",
                    provider=provider_id,
                    model=model_id,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    duration_ms=generation["duration_ms"],
                )

            # 7. Background task: roll the conversation summary forward.
            # Fire-and-forget *after* the response has streamed, so a slow (or failing) provider
            # call can never delay or break the reply the user already received.
            if should_summarize(actual_conversation_id, user_id):
                try:
                    # One at a time per conversation. The old code was cheap to duplicate because it
                    # bailed at a missing local model file; now each run is a real provider call, so
                    # overlapping tasks on a long conversation would be a real spend.
                    if actual_conversation_id not in _summarizing:
                        _summarizing.add(actual_conversation_id)

                        async def _summarize(cid=actual_conversation_id, pid=provider_id,
                                             mid=model_id, key=ctx.api_key, burl=base_url):
                            try:
                                # Only what the summary does not already cover — feeding it the same window the prompt
                                # injects made the summary a lossy duplicate of visible text.
                                hist = get_unsummarized_messages(cid, user_id)
                                await generate_summary(
                                    cid, hist, user_id,
                                    provider_id=pid or "", model_id=mid or "",
                                    api_key=key, base_url=burl,
                                )
                            finally:
                                _summarizing.discard(cid)

                        asyncio.create_task(_summarize())
                except Exception as exc:
                    logger.warning("Summary scheduling failed: %s", exc)

            # Done is emitted here, never inside `finally`: yielding from a finally breaks
            # async-generator close (RuntimeError on client abort) and double-emits when the
            # provider already sent its own done.
            yield ModelEvent.done()

        finally:
            self.session_manager.stop_streaming(chat_request.sessionId)
            # Clean up provider's aiohttp session to avoid unclosed connector warnings
            # (asyncio is imported at module scope — no local import, or it would make
            # `asyncio` a function-local name and break earlier asyncio.to_thread calls).
            try:
                session = getattr(provider, '_session', None)
                if session and not session.closed:
                    asyncio.ensure_future(session.close())
            except Exception:
                pass

    async def cancel_chat(self, session_id: str) -> bool:
        """Cancel an active chat session"""
        return self.session_manager.cancel_session(session_id)

# Singleton access
_orchestrator = None

def get_orchestrator() -> OrchestratorController:
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = OrchestratorController()
    return _orchestrator
