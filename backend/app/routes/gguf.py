"""
GGUF Model Management Routes
Unified GGUF model operations with WebSocket support
"""
from fastapi import APIRouter, WebSocket, HTTPException, BackgroundTasks, UploadFile, File, Depends
from fastapi.responses import JSONResponse
import os
import shutil
from typing import Dict, List
from pathlib import Path

from app.services.gguf_resolver import gguf_resolver
from app.services.gguf_downloader import gguf_downloader
from app.services.gguf_manager import (
    list_local_models, delete_local_model, validate_gguf_file, get_model_metadata,
    is_gguf_filename, to_gguf_filename,
)
from app.hardware.detection import check_gguf_compatibility
from app.security.auth.dependencies import get_current_user, require_permission
from app.core.error_handlers import safe_path

router = APIRouter(prefix="/api/models")

@router.post("/resolve")
async def resolve_gguf_model(resolve_request: dict, _: dict = Depends(require_permission("models.install"))):
    """
    Resolve HuggingFace repo, tag, or URL to GGUF files
    
    Request:
    {
        "input": "huggingface/repo", 
        "input": "huggingface/repo:tag",
        "input": "https://huggingface.co/repo/resolve/main/model.gguf"
    }
    
    Response:
    {
        "type": "repository" | "direct" | "error",
        "repo_id": "string",  // for repository type
        "tag": "string",      // for repository type  
        "files": [            // for repository type
            {
                "filename": "model.gguf",
                "url": "https://...",
                "size": 123456789,
                "human_size": "1.2GB",
                "compatibility": {
                    "compatibility": "compatible" | "warning" | "incompatible",
                    "vram_ok": true,
                    "cpu_ram_ok": true,
                    "warnings": ["warning message"],
                    "requirements": {
                        "vram_gb_required": 4.2,
                        "cpu_ram_gb_required": 8.4,
                        "note": "Estimates based on model size"
                    },
                    "hardware": {
                        "gpu_available": true,
                        "gpu_vram_gb": 8.0,
                        "cpu_ram_gb": 16.0
                    }
                }
            }
        ],
        "file_url": "string",  // for direct type
        "filename": "string",  // for direct type
        "size": 123456789,     // for direct type
        "human_size": "1.2GB", // for direct type
        "compatibility": {...} // for direct type
    }
    """
    try:
        input_str = resolve_request.get("input", "").strip()
        if not input_str:
            raise HTTPException(status_code=400, detail="Input parameter is required")
        
        result = gguf_resolver.resolve_model(input_str)
        
        if result.get("type") == "error":
            raise HTTPException(status_code=400, detail=result.get("error", "Resolution failed"))
        
        return result
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in resolve endpoint: {e}")
        raise HTTPException(status_code=500, detail=f"Internal server error: {str(e)}")

@router.post("/download")
async def start_gguf_download(download_request: dict, _: dict = Depends(require_permission("models.install"))):
    """
    Start GGUF download with WebSocket progress tracking
    
    Request:
    {
        "file_url": "https://huggingface.co/.../model.gguf",
        "filename": "model.gguf"  // optional, will be extracted from URL if not provided
    }
    
    Response:
    {
        "task_id": "uuid-string",
        "status": "starting",
        "websocket_url": "/api/models/download-ws/{task_id}"
    }
    """
    try:
        file_url = download_request.get("file_url", "").strip()
        filename = download_request.get("filename", "").strip()
        subdir = download_request.get("subdir", "").strip()  # e.g. "vision/Qwen3-VL-2B..."

        if not file_url:
            raise HTTPException(status_code=400, detail="file_url parameter is required")

        # Extract filename from URL if not provided
        if not filename:
            from urllib.parse import urlparse
            parsed_url = urlparse(file_url)
            filename = Path(parsed_url.path).name
            if not is_gguf_filename(filename):
                filename = f"model_{filename}.gguf"

        # `.gguf_file` (HF repos that stash files) is stored as `.gguf`
        filename = to_gguf_filename(filename)
        if not filename.endswith('.gguf'):
            raise HTTPException(status_code=400, detail="Filename must end with .gguf")

        # Compute target dir: one bundle = one folder, models/gguf/<bundle-id>/ (original
        # filenames kept — an mmproj is not renamed to a canonical name). A caller-supplied
        # subdir is only honored when kept inside the models tree.
        from app.services.gguf_manager import get_models_base, bundle_id
        target_dir = None
        if subdir:
            target_dir = safe_path(get_models_base(), subdir)
        else:
            target_dir = safe_path(get_models_base() / "gguf", bundle_id(filename))

        # Start download
        task_id = await gguf_downloader.start_download(file_url, filename, target_dir)

        return {
            "task_id": task_id,
            "status": "starting",
            "websocket_url": f"/api/models/download-ws/{task_id}",
            "filename": filename,
            "target_dir": str(target_dir) if target_dir else None
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error starting download: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to start download: {str(e)}")

@router.post("/download/bundle")
async def start_gguf_bundle(download_request: dict, _: dict = Depends(require_permission("models.install"))):
    """Download a GGUF model bundle (main GGUF + optional mmproj) as one task.

    Request:
    {
        "bundle_id": "gemma-3-4b-it",          // or "subdir": "gguf/gemma-3-4b-it"
        "label": "gemma-3-4b-it",               // optional display label
        "files": [
            {"file_url": "https://...", "filename": "gemma-3-4b-it-Q4_K_M.gguf", "size_bytes": 123},
            {"file_url": "https://...", "filename": "mmproj-model-f16.gguf", "size_bytes": 456}
        ]
    }
    Response: {task_id, status, websocket_url}
    """
    try:
        files = download_request.get("files") or []
        if not files:
            raise HTTPException(status_code=400, detail="files parameter is required")

        bundle_ref = (download_request.get("subdir") or download_request.get("bundle_id") or "").strip()
        if not bundle_ref:
            raise HTTPException(status_code=400, detail="bundle_id parameter is required")
        from app.services.gguf_manager import get_models_base
        base = get_models_base()
        # bundle_id is a folder name under models/gguf; subdir is models-relative.
        target_dir = safe_path(base, bundle_ref) if download_request.get("subdir") else safe_path(base / "gguf", bundle_ref)

        entries = []
        for f in files:
            url = (f.get("file_url") or f.get("url") or "").strip()
            filename = (f.get("filename") or "").strip()
            if not url or not filename:
                raise HTTPException(status_code=400, detail="Each file needs file_url and filename")
            filename = to_gguf_filename(filename)
            if not filename.endswith(".gguf"):
                raise HTTPException(status_code=400, detail="Filename must end with .gguf")
            entries.append({
                "url": url, "filename": filename, "target_dir": target_dir,
                "size_bytes": f.get("size_bytes") or f.get("size") or 0,
            })

        label = download_request.get("label") or bundle_ref
        task_id = await gguf_downloader.start_bundle(entries, label)
        return {
            "task_id": task_id,
            "status": "starting",
            "websocket_url": f"/api/models/download-ws/{task_id}",
            "target_dir": str(target_dir),
        }
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error starting bundle download: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to start bundle download: {str(e)}")


@router.websocket("/download-ws/{task_id}")
async def download_progress_websocket(websocket: WebSocket, task_id: str, _: dict = Depends(require_permission("models.install"))):
    """
    WebSocket endpoint for real-time download progress
    
    Connects to: ws://localhost:7070/api/models/download-ws/{task_id}
    
    Messages received:
    {
        "task_id": "string",
        "status": "starting" | "downloading" | "completed" | "failed" | "exists" | "cancelled",
        "progress": 0-100,
        "downloaded_bytes": 123456,
        "total_bytes": 123456789,
        "filename": "model.gguf",
        "error": "error message"  // only for failed status
    }
    """
    await websocket.accept()
    
    try:
        # Register WebSocket for this task
        await gguf_downloader.register_websocket(task_id, websocket)
        
        # Keep connection alive and handle messages
        while True:
            # Wait for any message (client can send ping or other messages)
            data = await websocket.receive_text()
            
            # Client can send "close" to disconnect
            if data.strip().lower() == "close":
                break
                
            # Client can send "cancel" to cancel download
            if data.strip().lower() == "cancel":
                gguf_downloader.cancel_download(task_id)
                break
    
    except WebSocketDisconnect:
        # Client disconnected normally
        pass
    except Exception as e:
        logger.error(f"WebSocket error for task {task_id}: {e}")
    finally:
        # Unregister WebSocket
        gguf_downloader.unregister_websocket(task_id, websocket)

@router.get("/downloads")
async def list_downloads(_: dict = Depends(require_permission("models.install"))):
    """List all active/queued download tasks (for progress resync)."""
    return {"downloads": list(gguf_downloader.get_active_downloads().values())}


@router.get("/download/status/{task_id}")
async def get_download_status(task_id: str, _: dict = Depends(require_permission("models.install"))):
    """
    Get download task status via HTTP (alternative to WebSocket)
    
    Response:
    {
        "task_id": "string",
        "status": "starting" | "downloading" | "completed" | "failed" | "exists" | "cancelled",
        "progress": 0-100,
        "downloaded_bytes": 123456,
        "total_bytes": 123456789,
        "filename": "model.gguf",
        "error": "error message"  // only for failed status
    }
    """
    status = gguf_downloader.get_download_status(task_id)
    if not status:
        raise HTTPException(status_code=404, detail="Download task not found")
    
    return status

@router.delete("/vision/{model_name}")
async def delete_vision_model(model_name: str, _: dict = Depends(require_permission("models.install"))):
    """Delete a vision bundle directory (models/vision/<name>/)."""
    from app.services.gguf_manager import delete_vision_model as _del_vision
    result = _del_vision(model_name)
    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result.get("message", "Delete failed"))
    return result


@router.delete("/{model_name}")
async def delete_gguf_model(model_name: str, _: dict = Depends(require_permission("models.install"))):
    """
    Delete local GGUF model
    
    Response:
    {
        "status": "success" | "error",
        "message": "Model deleted successfully" | "Error message"
    }
    """
    try:
        # Validate model name
        model_name = to_gguf_filename(model_name)
        if not model_name.endswith('.gguf'):
            model_name = f"{model_name}.gguf"
        
        result = delete_local_model(model_name)
        
        if result.get("status") == "error":
            raise HTTPException(status_code=400, detail=result.get("message", "Delete failed"))
        
        return result
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting model {model_name}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to delete model: {str(e)}")

@router.post("/upload")
async def upload_gguf_model(file: UploadFile = File(...), _: dict = Depends(require_permission("models.install"))):
    """
    Upload GGUF model file
    
    Response:
    {
        "status": "success" | "error",
        "filename": "uploaded_model.gguf",
        "size": 123456789,
        "message": "Upload successful" | "Error message"
    }
    """
    try:
        # Validate file type (`.gguf_file` is stored as `.gguf`)
        if not file.filename or not is_gguf_filename(file.filename):
            raise HTTPException(status_code=400, detail="Only .gguf files are allowed")
        stored_name = to_gguf_filename(Path(file.filename).name)

        # Define upload directory
        upload_dir = Path(__file__).parent.parent.parent / "models"
        upload_dir.mkdir(exist_ok=True)

        file_path = upload_dir / stored_name

        # Check if file already exists
        if file_path.exists():
            raise HTTPException(status_code=400, detail=f"File {stored_name} already exists")
        
        # Save uploaded file
        with open(file_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        
        # Validate the GGUF file
        validation_result = validate_gguf_file(str(file_path))
        if not validation_result.get("valid", False):
            # Delete invalid file
            file_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=400, 
                detail=f"Invalid GGUF file: {validation_result.get('error', 'Unknown error')}"
            )
        
        file_size = file_path.stat().st_size
        
        return {
            "status": "success",
            "filename": stored_name,
            "size": file_size,
            "human_size": gguf_resolver._format_file_size(file_size),
            "message": "File uploaded successfully"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error uploading file: {e}")
        raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)}")

@router.get("/compatibility/{model_name}")
async def check_model_compatibility(model_name: str, _: dict = Depends(require_permission("models.install"))):
    """
    Check hardware compatibility for local GGUF model
    
    Response:
    {
        "compatible": true | false,
        "warnings": ["warning messages"],
        "requirements": {
            "vram_gb_required": 4.2,
            "cpu_ram_gb_required": 8.4
        },
        "hardware": {
            "gpu_available": true,
            "gpu_vram_gb": 8.0,
            "cpu_ram_gb": 16.0
        }
    }
    """
    try:
        # Validate model name
        model_name = to_gguf_filename(model_name)
        if not model_name.endswith('.gguf'):
            model_name = f"{model_name}.gguf"
        
        models_dir = Path(__file__).parent.parent.parent / "models"
        model_path = models_dir / model_name
        
        if not model_path.exists():
            raise HTTPException(status_code=404, detail="Model not found")
        
        # Check compatibility
        compatibility = check_gguf_compatibility(str(model_path))
        
        return compatibility
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error checking compatibility for {model_name}: {e}")
        raise HTTPException(status_code=500, detail=f"Compatibility check failed: {str(e)}")

@router.get("/local")
async def list_local_gguf_models(_: dict = Depends(require_permission("models.read"))):
    """
    List local GGUF models (delegates to existing local_models endpoint)

    Response: {"models": [...]}
    """
    models = list_local_models()
    return {"models": models}

# Import logger at module level
import logging
logger = logging.getLogger(__name__)


# ── GGUF Engine Config ────────────────────────────────────────────────
from app.providers.local.gguf import get_gguf_provider
from pydantic import BaseModel, Field


class GGUFConfigRequest(BaseModel):
    n_ctx: int | None = Field(default=None, gt=0)
    n_gpu_layers: int | None = None
    cache_type_k: str | None = None
    cache_type_v: str | None = None
    parallel: int | None = Field(default=None, ge=1)
    jinja: bool | None = None


@router.get("/gguf/config")
async def get_gguf_config(_: dict = Depends(require_permission("models.read"))):
    """Get effective GGUF engine configuration (env defaults + user overrides)."""
    provider = get_gguf_provider()
    return provider.get_config()


@router.post("/gguf/config")
async def set_gguf_config(
    req: GGUFConfigRequest,
    _: dict = Depends(require_permission("settings.write"))
):
    """Update GGUF engine configuration via UI.
    If a model is loaded, it will be unloaded — the next load uses the new config.
    """
    provider = get_gguf_provider()
    overrides = {k: v for k, v in req.model_dump().items() if v is not None}
    return provider.update_config(overrides)


@router.get("/gguf/gpu")
async def get_gguf_gpu(_: dict = Depends(require_permission("models.read"))):
    """Return detected GPU + managed llama-server binary + whether GPU layers are enabled."""
    from app.hardware.detection import detect_gpu_cli
    from app.core.config_manager import get_config
    from app.providers.local.gguf import get_gguf_provider
    from app.providers.local.llama_server import resolve_server_bin

    gpu = detect_gpu_cli()
    cfg = get_gguf_provider().get_config()
    gpu_layers = cfg.get("n_gpu_layers", 0)
    try:
        server_bin = resolve_server_bin(configured=get_config().gguf.server_bin)
    except Exception:
        server_bin = ""
    return {
        "gpu": gpu,
        "has_gpu": gpu is not None,
        "vram_gb": (gpu or {}).get("vram_gb", 0),
        "server_bin": server_bin,
        # The llama-server binary ships GPU support; this just reflects whether GPU layers are on
        # and a runnable binary exists.
        "gpu_accelerated": bool(server_bin) and gpu is not None and gpu_layers < 0,
    }


@router.post("/gguf/gpu-install")
async def install_gguf_gpu(_: dict = Depends(require_permission("models.install"))):
    """Deprecated: text GGUF runs on the llama-server binary (GPU support ships with it).

    Reports whether a usable llama-server is resolvable. Kept so existing UI/clients don't break.
    """
    from app.runtime.installer import get_runtime_installer
    return get_runtime_installer().install_gguf_gpu()
