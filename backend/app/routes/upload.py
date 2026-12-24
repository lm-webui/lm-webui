"""
Dedicated file upload processing routes
Centralizes all file upload functionality with flexible processing options

This is the single upload endpoint for all file types:
- General files (documents, images, spreadsheets) -> RAG processing
- GGUF model files -> Model management system
- Other specialized file types with appropriate routing
"""

from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Depends
from fastapi.responses import JSONResponse
from typing import Optional, List, Dict, Any
import asyncio
import json
import logging
import os
from pathlib import Path

from app.services.file_processor import FileProcessor
from app.security.auth.dependencies import get_current_user
from app.database import get_db
from app.core.error_handlers import (
    ValidationException, NotFoundException, BaseAPIException,
    validate_required_field, validate_file_extension,
    with_error_handling, safe_path
)
from app.services.gguf_manager import validate_gguf_file
from app.services.gguf_resolver import gguf_resolver
from app.core.config_manager import get_media_dir

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/upload", tags=["upload"])

# Initialize service
try:
    file_processor = FileProcessor()
except Exception as e:
    logger.error(f"Failed to initialize FileProcessor: {e}")
    file_processor = None

# Supported file types for general uploads
SUPPORTED_TYPES = {
    'image': ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tiff', '.webp'],
    'document': ['.pdf', '.docx', '.pptx', '.ppt', '.txt', '.md', '.py', '.js', '.ts', '.html', '.css', '.json'],
    'spreadsheet': ['.xlsx', '.xls', '.csv'],
    'audio': ['.mp3', '.wav', '.m4a', '.flac', '.ogg', '.aac']
}

# Upload type configurations
UPLOAD_TYPES = {
    'general': {
        'description': 'General files for RAG processing',
        'allowed_extensions': [ext for category in SUPPORTED_TYPES.values() for ext in category],
        'max_size_mb': 100,
        'processor': 'rag_processor'
    },
    'model': {
        'description': 'GGUF model files',
        'allowed_extensions': ['.gguf'],
        'max_size_mb': 10000,  # 10GB for large models
        'processor': 'model_manager',
        'upload_dir': 'models'
    },
    'image_generation': {
        'description': 'Images for generation reference',
        'allowed_extensions': ['.jpg', '.jpeg', '.png', '.webp'],
        'max_size_mb': 20,
        'processor': 'image_processor',
        'upload_dir': 'generated/reference'
    }
}

def _max_bytes(upload_type: str) -> int:
    """The configured ceiling for an upload type — previously declared and never read."""
    return UPLOAD_TYPES[upload_type]['max_size_mb'] * 1024 * 1024


def _reserve_dest(base: Path, filename: str, unique: bool = True) -> tuple[Path, int]:
    """Atomically reserve `base`/filename and return (path, open fd).

    O_CREAT|O_EXCL closes the exists()-then-open() race: two concurrent same-name uploads
    can no longer pick the same path and overwrite each other. With `unique`, a taken name
    bumps to -1, -2…; otherwise FileExistsError propagates. `filename` is client-controlled,
    so it goes through safe_path first.
    """
    dest = safe_path(base, filename)
    stem, ext = dest.stem, dest.suffix
    counter = 1
    while True:
        try:
            fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            return dest, fd
        except FileExistsError:
            if not unique:
                raise
            dest = safe_path(base, f"{stem}-{counter}{ext}")
            counter += 1


async def save_upload(file: UploadFile, dest: Path, max_bytes: int, fd: int) -> int:
    """Stream `file` into a reserved fd, aborting past `max_bytes`. Returns bytes written.

    Streams rather than `await file.read()` so a 10 GB body can't be buffered into RAM,
    and caps the stream itself because Content-Length is absent or wrong often enough
    not to be trusted. Any partial file is removed before raising.
    """
    written = 0
    with os.fdopen(fd, "wb") as out:
        while chunk := await file.read(1 << 20):
            written += len(chunk)
            if written > max_bytes:
                out.close()
                dest.unlink(missing_ok=True)
                raise ValidationException(
                    message=f"File exceeds {max_bytes // (1024 * 1024)} MB limit",
                    details={"filename": dest.name},
                )
            out.write(chunk)
    return written


# Strong references to in-flight upload jobs (asyncio drops unreferenced tasks).
_bg_tasks: set[asyncio.Task] = set()


def _schedule_processing(file_path: str, final_filename: str, conversation_id: Optional[str], user_id: int) -> bool:
    """Run OCR/extraction then RAG indexing per file, off the event loop and in parallel.

    One task per file via to_thread so a slow OCR job doesn't serialize other uploads or
    lag the response. RAG still runs after extraction because it reads the stored text.
    """
    if not file_processor:
        return False

    def _work():
        try:
            file_processor.process_file(file_path, conversation_id or "global", user_id)
        except Exception as e:
            logger.warning(f"Text extraction failed for {final_filename}: {e}")
        try:
            from app.core.config_manager import get_config
            if get_config().rag.enabled:
                from app.rag.processor import RAGProcessor
                RAGProcessor().process_file(file_path, final_filename, conversation_id, user_id)
        except Exception as e:
            logger.warning(f"RAG indexing failed for {final_filename}: {e}")

    task = asyncio.create_task(asyncio.to_thread(_work))
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return True


@router.post("/files")
@with_error_handling(
    error_message="File upload failed",
    error_type="VALIDATION_ERROR",
    status_code=400
)
async def upload_files(
    files: List[UploadFile] = File(..., alias="files"),
    upload_type: str = Form("general"),
    conversation_id: Optional[str] = Form(None),
    metadata: Optional[str] = Form(None),
    user_id: dict = Depends(get_current_user)
):
    """
    Unified file upload endpoint for all file types with authentication.
    
    Parameters:
    - files: List of files to upload
    - upload_type: Type of upload ("general", "model", "image_generation")
    - conversation_id: Optional conversation ID for context
    - metadata: Optional JSON metadata string
    - user_id: Authenticated user from JWT
    
    Returns standardized response with upload results.
    """
    # Validate upload type
    if upload_type not in UPLOAD_TYPES:
        raise ValidationException(
            message=f"Invalid upload type: {upload_type}",
            details={"valid_types": list(UPLOAD_TYPES.keys())}
        )
    
    # Parse metadata if provided
    parsed_metadata = {}
    if metadata:
        try:
            parsed_metadata = json.loads(metadata)
        except json.JSONDecodeError:
            raise ValidationException(
                message="Invalid metadata JSON",
                details={"metadata": metadata}
            )
    
    # Process files based on upload type
    if upload_type == "general":
        # RBAC Check: Only admin can upload to global Knowledge Base
        if (not conversation_id or conversation_id == "global") and user_id.get("role") != "admin":
            raise HTTPException(
                status_code=403,
                detail="Admin access required for Knowledge Base upload"
            )
            
        return await _handle_general_upload(
            files, conversation_id, parsed_metadata, user_id
        )
    elif upload_type == "model":
        return await _handle_model_upload(files, parsed_metadata, user_id)
    elif upload_type == "image_generation":
        return await _handle_image_generation_upload(
            files, parsed_metadata, user_id
        )
    else:
        # This shouldn't happen due to validation above
        raise ValidationException(
            message=f"Unhandled upload type: {upload_type}",
            details={"upload_type": upload_type}
        )

# Helper functions for different upload types
async def _handle_general_upload(
    files: List[UploadFile],
    conversation_id: Optional[str],
    metadata: Dict[str, Any],
    user_id: dict
) -> Dict[str, Any]:
    """Handle general file uploads for RAG processing"""
    results = []
    db = get_db()
    cursor = db.cursor()

    # Ensure uploads directory exists using configuration manager
    media_dir = get_media_dir()
    uploads_dir = media_dir / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)

    for file in files:
        # Validate file
        validate_required_field(file.filename, "filename")
        validate_file_extension(
            file.filename,
            UPLOAD_TYPES['general']['allowed_extensions']
        )
        
        # Reserve a unique filename atomically (handles duplicates + concurrent uploads), traversal-safe
        original_filename = file.filename
        file_extension = original_filename.split('.')[-1] if '.' in original_filename else 'bin'
        file_path, fd = _reserve_dest(uploads_dir, original_filename)
        final_filename = file_path.name

        # Save file to disk
        file_size = await save_upload(
            file, file_path, _max_bytes('general'), fd
        )

        # Determine generic file type for DB
        file_type_db = "document"
        ext = f".{file_extension.lower()}"
        if ext in SUPPORTED_TYPES['image']:
            file_type_db = "image"
        elif ext in SUPPORTED_TYPES['spreadsheet']:
            file_type_db = "spreadsheet"
        elif ext in SUPPORTED_TYPES['audio']:
            file_type_db = "audio"

        # Insert into media library with authenticated user ID
        cursor.execute("""
            INSERT INTO media_library (
                user_id, filename, file_path, file_type, file_size,
                conversation_id, media_type, uploaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        """, (
            user_id["id"],
            final_filename,
            str(file_path),
            file.content_type or "application/octet-stream",  # NOT NULL column; fallback if missing
            file_size,
            conversation_id,
            file_type_db
        ))

        media_id = cursor.lastrowid
        # Commit before scheduling so the worker's own DB connection sees this row.
        db.commit()

        # Trigger background processing (OCR/extraction → RAG indexing), one parallel task per file
        processing_queued = _schedule_processing(
            str(file_path), final_filename, conversation_id, user_id["id"]
        )
        if not processing_queued:
            logger.warning(f"FileProcessor not initialized, skipping processing for {final_filename}")

        results.append({
            "success": True,
            "filename": final_filename,
            "media_id": media_id,
            "file_path": str(file_path),
            "file_size": file_size,
            "content_type": file.content_type or "application/octet-stream",
            "processing_queued": processing_queued,
            "upload_type": "general"
        })
    
    return {
        "success": True,
        "results": results,
        "total_files": len(results),
        "user_id": user_id["id"],
        "upload_type": "general"
    }

async def _handle_model_upload(
    files: List[UploadFile],
    metadata: Dict[str, Any],
    user_id: dict
) -> Dict[str, Any]:
    """Handle GGUF model file uploads"""
    if len(files) != 1:
        raise ValidationException(
            message="Model upload accepts exactly one file at a time",
            details={"files_count": len(files)}
        )
    
    file = files[0]
    
    # Validate file
    validate_required_field(file.filename, "filename")
    validate_file_extension(
        file.filename,
        UPLOAD_TYPES['model']['allowed_extensions']
    )
    
    # Define upload directory from config
    from app.core.config_manager import get_models_dir
    upload_dir = get_models_dir()
    upload_dir.mkdir(exist_ok=True)
    
    try:
        file_path, fd = _reserve_dest(upload_dir, file.filename, unique=False)
    except FileExistsError:
        raise ValidationException(
            message=f"File {file.filename} already exists",
            details={"filename": file.filename, "path": str(safe_path(upload_dir, file.filename))}
        )

    # Save uploaded file
    try:
        await save_upload(file, file_path, _max_bytes('model'), fd)
    except Exception:
        file_path.unlink(missing_ok=True)
        raise
    
    # Validate the GGUF file
    validation_result = validate_gguf_file(str(file_path))
    if not validation_result.get("valid", False):
        # Delete invalid file
        file_path.unlink(missing_ok=True)
        raise ValidationException(
            message=f"Invalid GGUF file: {validation_result.get('error', 'Unknown error')}",
            details={"validation_result": validation_result}
        )
    
    file_size = file_path.stat().st_size
    
    return {
        "success": True,
        "results": [{
            "filename": file.filename,
            "file_path": str(file_path),
            "file_size": file_size,
            "human_size": gguf_resolver._format_file_size(file_size),
            "upload_type": "model",
            "validation": validation_result
        }],
        "total_files": 1,
        "user_id": user_id["id"],
        "upload_type": "model",
        "message": "Model uploaded and validated successfully"
    }

async def _handle_image_generation_upload(
    files: List[UploadFile],
    metadata: Dict[str, Any],
    user_id: dict
) -> Dict[str, Any]:
    """Handle image uploads for generation reference"""
    results = []
    
    # Ensure upload directory exists — user-scoped so /generated can enforce ownership
    media_dir = get_media_dir()
    uploads_dir = media_dir / "generated" / "reference" / str(user_id["id"])
    uploads_dir.mkdir(parents=True, exist_ok=True)

    for file in files:
        # Validate file
        validate_required_field(file.filename, "filename")
        validate_file_extension(
            file.filename,
            UPLOAD_TYPES['image_generation']['allowed_extensions']
        )

        # Reserve a unique filename atomically, traversal-safe
        file_path, fd = _reserve_dest(uploads_dir, file.filename)
        final_filename = file_path.name

        # Save file
        file_size = await save_upload(
            file, file_path, _max_bytes('image_generation'), fd
        )

        results.append({
            "filename": final_filename,
            "file_path": str(file_path),
            "file_size": file_size,
            "upload_type": "image_generation",
            "url": f"/generated/reference/{user_id['id']}/{final_filename}"
        })
    
    return {
        "success": True,
        "results": results,
        "total_files": len(results),
        "user_id": user_id["id"],
        "upload_type": "image_generation",
        "message": "Images uploaded for generation reference"
    }

@router.get("/files/{file_id}/status")
@with_error_handling(
    error_message="Failed to get upload status",
    error_type="NOT_FOUND_ERROR",
    status_code=404
)
async def get_upload_status(file_id: str, user_id: dict = Depends(get_current_user)):
    db = get_db()
    cursor = db.cursor()
    cursor.execute("SELECT filename, file_path, media_type, extracted_text FROM media_library WHERE id = ? AND user_id = ?", (file_id, user_id["id"]))
    file_record = cursor.fetchone()

    if not file_record:
        raise NotFoundException(
            message="File not found",
            details={"file_id": file_id, "user_id": user_id["id"]}
        )

    return {
        "file_id": file_id,
        "filename": file_record[0],
        "file_path": file_record[1],
        "media_type": file_record[2],
        "status": "processed" if file_record[3] else "pending",
        "user_id": user_id["id"]
    }

@router.delete("/files/{filename}")
@with_error_handling(
    error_message="Failed to delete file",
    error_type="INTERNAL_ERROR",
    status_code=500
)
async def delete_uploaded_file(filename: str, user_id: dict = Depends(get_current_user)):
    """Delete uploaded file from storage and database"""
    validate_required_field(filename, "filename")
    
    db = get_db()
    cursor = db.cursor()
    cursor.execute("SELECT file_path FROM media_library WHERE filename = ? AND user_id = ?", (filename, user_id["id"]))
    file_record = cursor.fetchone()
    
    if not file_record:
        raise NotFoundException(
            message="File not found",
            details={"filename": filename, "user_id": user_id["id"]}
        )
    
    # Delete file from storage if it exists
    file_path = file_record[0]
    if file_path and os.path.exists(file_path):
        try:
            os.remove(file_path)
            logger.info(f"Deleted file from storage: {file_path}")
        except Exception as e:
            logger.warning(f"Failed to delete file from storage {file_path}: {e}")
            # Continue with database deletion even if storage deletion fails
    
    # Delete from database
    cursor.execute("DELETE FROM media_library WHERE filename = ? AND user_id = ?", (filename, user_id["id"]))
    db.commit()

    # Remove any RAG chunks for this file so deleted docs don't resurface.
    try:
        from app.rag.vector_store import delete_file_chunks
        delete_file_chunks(file_path, user_id["id"])
    except Exception as e:
        logger.warning(f"Failed to delete RAG chunks for {filename}: {e}")

    return {
        "success": True,
        "message": f"Deleted {filename}",
        "filename": filename,
        "user_id": user_id["id"]
    }

@router.get("/health")
async def health_check(_: dict = Depends(get_current_user)):
    return {"status": "healthy", "ingestion_service": "ready" if file_processor else "not_initialized"}


# Uploaded HTML/SVG/JS must never render inline on the app origin (stored-XSS); force download.
_ACTIVE_EXTENSIONS = {".html", ".htm", ".svg", ".js", ".mjs", ".json", ".xml", ".css"}


@router.get("/media/{media_id}")
async def get_media(media_id: int, user_id: dict = Depends(get_current_user)):
    """Serve an uploaded media file (auth-scoped) — used for message attachment thumbnails."""
    from pathlib import Path
    from fastapi.responses import FileResponse
    db = get_db()
    row = db.execute(
        "SELECT file_path FROM media_library WHERE id = ? AND user_id = ?",
        (media_id, user_id["id"]),
    ).fetchone()
    if not row or not row[0]:
        raise NotFoundException(
            message="Media not found",
            details={"media_id": media_id, "user_id": user_id["id"]},
        )
    path = Path(row[0])
    if not path.is_file():
        raise NotFoundException(message="Media file missing on disk", details={"media_id": media_id})
    headers = {"X-Content-Type-Options": "nosniff"}
    if path.suffix.lower() in _ACTIVE_EXTENSIONS:
        headers["Content-Disposition"] = f'attachment; filename="{path.name}"'
    return FileResponse(path, headers=headers)
