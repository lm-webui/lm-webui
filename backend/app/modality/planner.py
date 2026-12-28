"""
Smart-Modality — deterministic intent / request router.

Consumes an IntentResult from the IntentClassifier and produces the minimal
ExecutionPlan. The planner never does keyword matching itself — intent
classification lives in `intent_classifier.py`.

Principle: RAG is a capability, not the default. Plain chat skips retrieval.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List

from .intent_classifier import IntentRequest, IntentResult, ProcessingClass, classify, _is_image, IMG_SIGNAL_RE, has_live_hint


@dataclass
class ExecutionPlan:
    """What the orchestrator should run for this request (chat path)."""
    retrieve: bool = False      # run RAG retrieval (knowledge search)
    latent_retrieve: bool = False  # multimodal latent retrieval (granite-embedding + SigLIP)
    file_context: bool = False  # inject direct extracted text of attachments
    search: bool = False        # run web search (decided by the Tool Router)
    url_fetch: bool = False     # read an explicit webpage URL (Tool Router)
    tool_inputs: dict = field(default_factory=dict)  # {tool_id: ToolRequest.input} (Tool Router)
    vision: bool = False        # image attachment -> vision model
    vision_mode: str = "direct" # "direct" (VL answers) | "describe" (VL describes → selected LLM)
    diffusion: bool = False     # image generation
    transcribe: bool = False    # linked YouTube video → transcribe → summarize (Tool Router)
    processing_class: str = ""  # informational (DIRECT/LIVE/KNOWLEDGE/VISION/GENERATE)
    background: List[str] = field(default_factory=list)  # post-answer jobs


def _has_docs(refs: List[dict]) -> bool:
    return any(not _is_image(r) for r in (refs or []))


# Text signals that target one modality — used only when BOTH an image and a doc
# are attached, to avoid running both pipelines when the question clearly points
# at just one.
_DOC_HINTS = re.compile(
    r"\b(pdf|document|doc|file|summary|summar|read|page|paragraph|text|sheet|slides?|"
    r"attached|contents?|knowledge base)\b", re.I)


def _multimodal_enabled() -> bool:
    """True when multimodal latent retrieval can run (RAG on + SigLIP available).

    When False, the planner falls back to the granite-embedding text-only `retrieve` path so retrieval
    still works on SigLIP-less installs instead of silently querying empty latent tables.
    """
    try:
        from app.rag.embedder_multimodal import multimodal_enabled
        return multimodal_enabled()
    except Exception:
        return False


def _message_target(message: str) -> tuple[bool, bool]:
    """Return (targets_image, targets_document) from message text hints."""
    m = message or ""
    return bool(IMG_SIGNAL_RE.search(m)), bool(_DOC_HINTS.search(m))


def plan(
    *,
    message: str = "",
    file_references: List[dict] | None = None,
    web_search: bool = False,
    image_mode: bool = False,
    backfilled: bool = False,
) -> ExecutionPlan:
    """Classify intent, then build the minimal capability plan.

    ``backfilled``: file refs were inherited from conversation history (a follow-up),
    not attached to this message — used to avoid auto-triggering RAG on general follow-ups.
    """
    intent = classify(IntentRequest(
        message=message,
        file_references=file_references or [],
        web_search=web_search,
        image_mode=image_mode,
    ))

    p = ExecutionPlan(processing_class=intent.processing_class.value)
    has_images = any(_is_image(r) for r in (file_references or []))
    has_docs = _has_docs(file_references or [])

    # User's explicit image-mode intent overrides classification → force image generation.
    # With an image attached, also run vision (describe) so a t2i-only provider can
    # use the description; img2img-capable models get the raw image directly.
    if image_mode:
        p.diffusion = True
        if has_images:
            p.vision = True
            p.vision_mode = "describe"
        return p

    if intent.processing_class == ProcessingClass.GENERATE:
        p.diffusion = True
        return p  # image generation takes over

    # External routing (video / explicit URL / web search) belongs to the Tool Router, not
    # Smart-Modality. Checked above the LIVE branch because that branch returns early, and
    # deliberately below the image_mode / GENERATE returns: those own the request outright, and
    # an image-mode request with a pasted link must not also pay for a video transcription.
    # The web-search toggle is authoritative in BOTH directions and lives in the router. Search
    # composes with retrieval/vision: an attached document or image does not suppress a search
    # when the toggle is ON and the message itself carries a live cue (e.g. "latest news about
    # this report"); image generation and image mode still return before this point.
    from app.tools.router import route as route_tools
    tool_requests = route_tools(
        message=message,
        web_search=bool(web_search),
        live=intent.processing_class == ProcessingClass.LIVE or has_live_hint(message),
    )
    p.transcribe = any(r.tool_id == "video" for r in tool_requests)
    p.search = any(r.tool_id == "web_search" for r in tool_requests)
    p.url_fetch = any(r.tool_id == "url_fetch" for r in tool_requests)
    p.tool_inputs = {r.tool_id: r.input for r in tool_requests}

    if intent.processing_class == ProcessingClass.LIVE:
        return p

    # Mixed image + doc: run ONLY the pipeline the question targets (rec 2), to
    # avoid paying for RAG + vision + file_context on every message. Ambiguous
    # text ("what about both?") still runs both, with the VL describing the image
    # so the text LLM can compose with the doc context.
    if has_images and has_docs:
        img_hint, doc_hint = _message_target(message)
        if doc_hint and not img_hint:
            p.file_context = True
            if _multimodal_enabled():
                p.latent_retrieve = True
            else:
                p.retrieve = True
        elif img_hint and not doc_hint:
            p.vision = True
            p.vision_mode = "direct"
        else:
            p.vision = True
            p.vision_mode = "describe"
            p.file_context = True
            if _multimodal_enabled():
                p.latent_retrieve = True
            else:
                p.retrieve = True

    elif has_images:
        # Image-only → vision.
        p.vision = True
        p.vision_mode = intent.vision_mode

    elif intent.processing_class == ProcessingClass.KNOWLEDGE or has_docs:
        # Documents (or knowledge scope) → direct file context + retrieval.
        if has_docs:
            p.file_context = True
        # RAG only when the user targets past data: the message references a doc, OR a doc
        # was attached to THIS message (not merely backfilled conversation docs).
        targets_doc = bool(_DOC_HINTS.search(message))
        if targets_doc or (has_docs and not backfilled):
            if _multimodal_enabled():
                p.latent_retrieve = True
            else:
                p.retrieve = True

    # Web search (`search`) is set only by the Tool Router above: toggle ON + a live cue in the
    # message. It never fires on a technical keyword or without the toggle, and it composes with
    # retrieval/vision when the message asks for current information about the attached material.

    return p
