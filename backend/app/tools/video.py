"""video tool — turn a linked YouTube video into a transcript.

Prefers existing/auto captions (fetched without downloading the video); falls back to downloading
the audio and running ASR. The transcript is injected into context (not indexed) so the LLM can
summarize the video. Requires yt-dlp (+ a whisper backend for the ASR fallback); absent deps
degrade gracefully (skip transcription, never fabricate one).
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile

from app.capabilities.base import CapabilityContext
from app.capabilities.results import TranscriptResult
from app.modality.intent_classifier import YOUTUBE_RE

logger = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")


def _youtube_id(message: str) -> str | None:
    m = YOUTUBE_RE.search(message or "")
    return m.group(1) if m else None


def _vtt_to_text(raw: str) -> str:
    """Flatten WebVTT/SRT cue files into plain transcript text (timings, headers and tags stripped)."""
    lines: list[str] = []
    for ln in (raw or "").splitlines():
        s = ln.strip()
        if not s or s.upper().startswith(("WEBVTT", "NOTE", "KIND:", "LANGUAGE:")):
            continue
        if "-->" in s or s.isdigit():        # cue timing line / SRT sequence number
            continue
        s = _TAG_RE.sub("", s).strip()
        if s and (not lines or lines[-1] != s):  # auto captions repeat rolling lines
            lines.append(s)
    return " ".join(lines)


def _fetch_captions(url: str, tmp: str) -> tuple[str, str]:
    """Fetch existing/auto subtitles only (no media download). Returns (text, title)."""
    import yt_dlp
    opts = {
        "skip_download": True,
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitleslangs": ["en", "en-US", "en-GB", "a.en"],
        "subtitlesformat": "vtt/srt/best",
        "outtmpl": os.path.join(tmp, "sub"),
        "quiet": True,
        "no_warnings": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True) or {}
    title = info.get("title", "") or ""
    for f in sorted(os.listdir(tmp)):
        if f.endswith((".vtt", ".srt")):
            try:
                with open(os.path.join(tmp, f), encoding="utf-8", errors="ignore") as fh:
                    text = _vtt_to_text(fh.read())
            except Exception:
                continue
            if text:
                return text, title
    return "", title


def _main_transcript(audio_path: str, provider: str, model: str) -> str:
    from app.services.audio_transcriber import transcribe
    return transcribe(audio_path, provider, model)


async def execute(ctx: CapabilityContext) -> TranscriptResult:
    """If the message links a YouTube video, fetch its captions or transcribe its audio."""
    video_id = _youtube_id(ctx.chat_request.message)
    if not video_id:
        return TranscriptResult()
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Existing/auto captions — no media download, no ASR.
            try:
                text, title = await asyncio.to_thread(_fetch_captions, url, tmp)
            except Exception as exc:
                logger.info("Caption fetch unavailable for %s: %s", url, exc)
                text, title = "", ""
            if text.strip():
                logger.info("Video transcript from captions (%d chars): %s", len(text), url)
                ctx.transcript = text
                ctx.transcript_title = title
                ctx.transcript_url = url
                return TranscriptResult(text=text, title=title, url=url)

            # 2. Fallback: download best audio + ASR.
            from app.core.config_manager import get_config as _gc
            try:
                cfg = _gc()
                a_cfg = cfg.rag.multimodal.audio
                provider, model = a_cfg.asr_provider, a_cfg.asr_model
                max_bytes = int(cfg.tools.video.max_filesize_mb) * 1024 * 1024
            except Exception:
                provider, model, max_bytes = "faster_whisper", "tiny", 100 * 1024 * 1024
            if provider == "none":
                return TranscriptResult()

            import yt_dlp
            out = os.path.join(tmp, "audio.%(ext)s")
            ydl_opts = {
                "format": "bestaudio/best",
                "outtmpl": out,
                "max_filesize": max_bytes,
                "quiet": True,
                "no_warnings": True,
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True) or {}
                title = info.get("title", "") or title
                audio_path = next(
                    (os.path.join(tmp, f) for f in os.listdir(tmp) if f.startswith("audio.")),
                    None,
                )
            if not audio_path:
                return TranscriptResult()
            # Transcribe off the event loop.
            text = await asyncio.to_thread(_main_transcript, audio_path, provider, model)
            if not text.strip():
                return TranscriptResult()
            ctx.transcript = text
            ctx.transcript_title = title
            ctx.transcript_url = url
            return TranscriptResult(text=text, title=title, url=url)
    except Exception as exc:
        logger.warning("YouTube transcription failed: %s", exc)
        return TranscriptResult()
