"""file_context capability — inject extracted text of attachments."""
from __future__ import annotations

import asyncio
import logging
import os

from .base import CapabilityContext
from .results import FileResult

logger = logging.getLogger(__name__)


async def execute(ctx: CapabilityContext) -> FileResult:
    """Read attachment text from media_library and return a FileResult."""
    if not ctx.chat_request or not ctx.chat_request.file_references:
        return FileResult()
    from app.database import get_db
    db = get_db()
    try:
        cursor = db.cursor()
        parts = []
        for ref in ctx.chat_request.file_references:
            file_id = ref.get("media_id") or ref.get("id")
            if not file_id:
                continue
            cursor.execute(
                "SELECT filename, extracted_text, file_path FROM media_library WHERE id = ?",
                (file_id,),
            )
            row = cursor.fetchone()
            if not row:
                continue
            filename, extracted, file_path = row[0], row[1], row[2]
            if not extracted and file_path and os.path.exists(file_path):
                # Upload extraction runs as a background task that may not have finished
                # yet (or failed) — extract on demand so the chat still sees the document.
                try:
                    from app.services.file_processor import FileProcessor
                    result = await asyncio.to_thread(
                        FileProcessor().process_file, file_path,
                        ctx.conversation_id, ctx.user_id,
                    )
                    if result.get("status") == "success":
                        extracted = result.get("text") or ""
                except Exception as exc:
                    logger.warning("On-demand extraction failed for %s: %s", filename, exc)
            if extracted:
                parts.append(f"--- {filename} ---\n{extracted}")
        return FileResult(text="\n\n".join(parts))
    finally:
        db.close()
