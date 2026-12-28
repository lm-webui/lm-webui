"""vision capability — collect image attachments and pick a vision provider."""
from __future__ import annotations

import asyncio
import logging

from .base import CapabilityContext
from .results import VisionResult
from app.modality.intent_classifier import IMG_SIGNAL_RE
from app.core.prompts import VISION_DESCRIBE_BASE, VISION_SPATIAL_APPEND, VISION_TECH_APPEND

logger = logging.getLogger(__name__)

# Routing keywords (not prompts) — decide when to append spatial/technical guidance.
_SPATIAL_WORDS = ('left', 'right', 'above', 'below', 'spatial', 'position', 'location', 'near',
                  'far', 'between', 'layout', 'behind', 'front')
_TECH_WORDS = ('connector', 'port', 'component', 'circuit', 'pcb', 'pin', 'solder', 'label',
               'technical', 'diagram', 'chart', 'hardware', 'cable', 'slot')


async def _describe(provider, images: list, message: str = "") -> str:
    """One-shot VL describe pass — produces text the selected LLM composes from."""
    from app.providers.schemas import GenerateRequest
    prompt = VISION_DESCRIBE_BASE
    m = (message or "").lower()
    if any(w in m for w in _SPATIAL_WORDS):
        prompt += VISION_SPATIAL_APPEND
    if any(w in m for w in _TECH_WORDS):
        prompt += VISION_TECH_APPEND
    req = GenerateRequest(
        model="vision",
        messages=[{"role": "user", "content": prompt}],
        images=images,
        max_tokens=500,
        stream=False,
    )
    try:
        resp = await provider.generate(req)
        return (resp.content or "").strip()
    except Exception as exc:
        logger.warning("Vision describe pass failed: %s", exc)
        return ""


def _needs_vision(ctx: CapabilityContext) -> bool:
    """Whether this request justifies starting the local vision runtime."""
    if getattr(ctx, "image_mode", False):
        return True
    if getattr(ctx, "vision_mode", "direct") != "describe":
        return True  # "direct" = a bare image question ("what's in this image")
    msg = (ctx.chat_request.message or "").strip()
    return bool(IMG_SIGNAL_RE.search(msg))


def _user_vision_model(user_id: int) -> str:
    """Return the user's default vision model (Settings → Inference), or ''."""
    try:
        import json as _json
        from app.database import get_db
        db = get_db()
        try:
            row = db.execute(
                "SELECT settings_json FROM user_settings WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row and row[0]:
                return (_json.loads(row[0]).get("defaultVisionModel") or "").strip()
        finally:
            db.close()
    except Exception:
        pass
    return ""


def _health(model: str) -> bool:
    """Capability health: runtime (llama-server) + model bundle + mmproj."""
    try:
        from app.core.config_manager import get_config
        from app.providers.local.llama_server import resolve_server_bin
        from app.runtime.vision_runtime import vision_runtime
        # Same binary resolution as vision_runtime.start() — LLAMA_SERVER_BIN, gguf.server_bin,
        # $LMWEBUI_HOME/bin, PATH — not just shutil.which.
        resolve_server_bin(configured=get_config().gguf.server_bin)
        vision_runtime.model = model
        bundle = vision_runtime.resolve_bundle()
        return bool(bundle and bundle.get("mmproj"))
    except Exception:
        return False


def collect_image_data_uris(file_references: list) -> list:
    """Return base64 data-URIs of image attachments (for the vision path).

    Resolves each image ref by priority: a direct local `file_path`/`url` on the ref, then
    `media_library` by `media_id`/`id`, then by `filename`.
    """
    import base64
    import os as _os
    from app.database import get_db
    from app.core.config_manager import get_media_dir
    from app.core.error_handlers import safe_path
    media_dir = get_media_dir()
    db = None
    try:
        db = get_db()
        cur = db.cursor()
    except Exception:
        if db is not None:
            db.close()
        return []
    try:
        uris = []
        for ref in file_references or []:
            ftype = (ref.get("type") or "").lower()
            mime = (ref.get("mime") or ref.get("content_type") or "")
            if ftype != "image" and not mime.startswith("image/"):
                continue
            # 1. Direct local path on the ref. This value comes straight from the request
            #    body, so it must resolve inside the media dir — otherwise a caller can
            #    name any readable file and have its bytes base64'd into the vision
            #    payload, and out to a cloud provider from there.
            url = ref.get("url")
            path = ref.get("file_path") or (url if isinstance(url, str) and not url.startswith(("http://", "https://", "data:")) else None)
            if path:
                try:
                    safe_path(media_dir, str(path))
                except Exception:
                    logger.warning("Rejected out-of-tree vision file reference")
                    path = None
            # 2. DB lookup by media id.
            if not path:
                fid = ref.get("media_id") or ref.get("id")
                if fid:
                    try:
                        cur.execute("SELECT file_path FROM media_library WHERE id = ?", (fid,))
                        r = cur.fetchone()
                        if r and r[0]:
                            path = r[0]
                    except Exception:
                        path = None
            # 3. DB lookup by filename.
            if not path:
                fname = ref.get("filename") or ref.get("name")
                if fname:
                    try:
                        cur.execute("SELECT file_path FROM media_library WHERE filename = ?", (fname,))
                        r = cur.fetchone()
                        if r and r[0]:
                            path = r[0]
                    except Exception:
                        path = None
            if not path or not _os.path.exists(str(path)):
                continue
            try:
                with open(str(path), "rb") as fh:
                    b64 = base64.b64encode(fh.read()).decode()
                mt = mime or "image/png"
                uris.append(f"data:{mt};base64,{b64}")
            except Exception:
                continue
        return uris
    finally:
        db.close()


def _compat_provider(vc):
    """Configured vision provider only if it's OpenAI-compatible (actually attaches images)."""
    if not getattr(vc, "provider", ""):
        return None
    try:
        from app.providers.factory import ProviderFactory
        from app.providers.remote.openai_compat import OpenAICompatProvider
        prov = ProviderFactory.get_provider(vc.provider)
        return prov if isinstance(prov, OpenAICompatProvider) else None
    except Exception:
        return None


async def describe_data_uris(uris: list, message: str = "", user_id: int = 1) -> str:
    """Describe image data-URIs with the configured/local vision model.

    Used as the t2i fallback: when the selected image provider/model can't take a
    source image (DALL-E, ComfyUI), we still want the user's image to influence the
    result, so a vision pass turns it into a text description. Returns "" if no vision
    model is available (caller keeps the plain prompt).
    """
    if not uris:
        return ""
    try:
        from app.core.config_manager import get_config as _vc
        vc = _vc().vision
        model = _user_vision_model(user_id) or getattr(vc, "model", "") or ""
        provider = _compat_provider(vc)
        if provider:
            return await _describe(provider, uris, message)
        if not model or not _health(model):
            return ""
        from app.runtime.vision_runtime import vision_runtime
        vision_runtime.model = model
        if not await vision_runtime.start():
            return ""
        # The compat base, not the OpenAI vendor: this is a local llama-server serving one
        # downloaded model, and a vendor's MODEL_HINTS would filter its own name away.
        from app.providers.remote.openai_compat import OpenAICompatProvider
        provider = OpenAICompatProvider("vision", "Vision (llama-server)", vision_runtime.base_url)
        return await _describe(provider, uris, message)
    except Exception:
        return ""


async def execute(ctx: CapabilityContext) -> VisionResult:
    """Collect image data-URIs and resolve the vision provider into ctx.

    Uses capability health (runtime + bundle + mmproj); if not ready, returns a
    not-ready result and falls back to normal chat.
    """
    if not ctx.chat_request or not ctx.chat_request.file_references:
        return VisionResult(ready=False)
    try:
        images = await asyncio.to_thread(
            collect_image_data_uris, ctx.chat_request.file_references
        ) or None
    except Exception as exc:
        logger.warning("Vision image collection failed: %s", exc)
        images = None

    ctx.images = images
    if not images:
        return VisionResult(images=None, ready=False)

    # Prefer a configured vision provider (e.g. ollama), else a local vision bundle.
    try:
        from app.core.config_manager import get_config as _vc
        vc = _vc().vision
        # The user's default vision model (Settings → Inference) wins; fall back to the global config.
        ctx.vision_model = _user_vision_model(ctx.user_id) or getattr(vc, "model", "") or ctx.model_id
        # Only OpenAI-compatible providers actually attach request.images (openai_compat.py);
        # GGUF/MLX would silently drop them — fall through to the local vision runtime instead.
        prov = _compat_provider(vc)
        if prov:
            ctx.vision_provider = prov
            ctx.vision_ready = True
            if getattr(ctx, "vision_mode", "direct") == "describe":
                desc = await _describe(prov, images, ctx.chat_request.message)
                ctx.vision_description = desc
                if desc:
                    return VisionResult(images=images, provider=prov, ready=True, text=desc)
                # Describe failed — fall back to direct so the image isn't dropped.
                ctx.vision_mode = "direct"
            return VisionResult(images=images, provider=prov, ready=True)

        # Rec 3: don't spin up llama-server for a text-only FOLLOW-UP that merely inherited a
        # previously-attached image (backfilled refs). A current message's own image always runs
        # vision — no keyword heuristic — so "explain this chart" works.
        if getattr(ctx, "backfilled_refs", False) and not _needs_vision(ctx):
            logger.info("Skipping vision runtime: backfilled follow-up doesn't request image analysis")
            ctx.vision_ready = False
            return VisionResult(images=images, provider=None, ready=False)

        # Local vision bundle — check capability health first.
        if not _health(ctx.vision_model):
            ctx.vision_error = (
                "no vision model available — install a vision bundle (main GGUF + mmproj) and set it as "
                "your default vision model in Settings → Inference"
            )
            logger.warning(ctx.vision_error)
            ctx.vision_ready = False
            return VisionResult(images=images, provider=None, ready=False)

        from app.runtime.vision_runtime import vision_runtime
        vision_runtime.model = ctx.vision_model
        if not await vision_runtime.start():
            ctx.vision_error = vision_runtime.last_error or "llama-server failed to start"
            logger.warning("Vision runtime failed to start: %s", ctx.vision_error)
            ctx.vision_ready = False
            return VisionResult(images=images, provider=None, ready=False)
        else:
            # Compat base, not the OpenAI vendor — see the note in _compat_provider above.
            from app.providers.remote.openai_compat import OpenAICompatProvider
            ctx.vision_provider = OpenAICompatProvider("vision", "Vision (llama-server)", vision_runtime.base_url)
            ctx.vision_ready = True
            # Vision mode comes from the intent classifier (direct vs describe).
            ctx.vision_mode = getattr(ctx, "vision_mode", "direct")
            if ctx.vision_mode == "direct":
                return VisionResult(images=images, provider=ctx.vision_provider, ready=True)
            desc = await _describe(ctx.vision_provider, images, ctx.chat_request.message)
            ctx.vision_description = desc
            if not desc:
                # Describe pass failed (empty) — fall back to direct so the VL still answers
                # with the image instead of silently dropping image context.
                ctx.vision_mode = "direct"
                return VisionResult(images=images, provider=ctx.vision_provider, ready=True)
            return VisionResult(images=images, provider=ctx.vision_provider, ready=True, text=desc)
    except Exception as exc:
        logger.warning("Vision config resolution failed: %s", exc)
        ctx.vision_error = f"vision setup failed: {exc}"
    ctx.vision_ready = False
    return VisionResult(images=images, provider=None, ready=False)
