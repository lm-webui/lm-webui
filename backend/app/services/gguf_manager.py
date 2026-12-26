# Local GGUF model management utility - Consolidated model listing functions
import os
import re
import shutil
import requests
import logging
from pathlib import Path
from typing import List, Dict, Optional
from urllib.parse import urlparse

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Models directory — unified with install.sh under ~/.lmwebui/models (via config_manager.get_models_dir()).
from app.core.config_manager import get_models_dir  # noqa: E402

MODELS_DIR = get_models_dir() / "gguf"
MODELS_DIR.mkdir(parents=True, exist_ok=True)

# Quant-ish filename token, e.g. Q4_K_M, Q8_0, IQ4_XS, F16, BF16, MXFP4.
_QUANT_RE = re.compile(
    r"(?:^|[-_.])(iq\d+(?:_[a-z0-9]+)*|q\d+(?:_[a-z0-9]+)*|bf16|f16|f32|fp16|fp8|mx[a-z0-9]+)"
    r"(?=[-_.]|$)",
    re.IGNORECASE,
)


def quant_token(filename: str) -> Optional[str]:
    """The quant token embedded in a GGUF filename, upper-cased, or None."""
    stem = Path(filename).name
    if stem.lower().endswith(".gguf"):
        stem = stem[:-5]
    matches = _QUANT_RE.findall(stem)
    return matches[-1].upper() if matches else None


def bundle_id(filename: str) -> str:
    """Folder/bundle name for a model file: filename minus `.gguf` and its quant token.

    `gemma-3-4b-it-Q4_K_M.gguf` -> `gemma-3-4b-it`. Keeps the original case.
    """
    name = Path(filename).name
    stem = name[:-5] if name.lower().endswith(".gguf") else name
    tokens = _QUANT_RE.findall(stem)
    if tokens:
        # Strip the last quant token and the separator right before it.
        m = list(_QUANT_RE.finditer(stem))[-1]
        start = m.start()
        if stem[start:start + 1] in "-_.":
            start += 1
        stem = stem[:start] + stem[m.end():]
    return stem.strip("-_.") or stem


def _is_mmproj(name: str) -> bool:
    return "mmproj" in name.lower()


# Some HF repos (e.g. Inkling Mainline_Support) stash GGUF files as `.gguf_file`.
GGUF_SUFFIXES = (".gguf", ".gguf_file")


def is_gguf_filename(name: str) -> bool:
    return Path(name).name.lower().endswith(GGUF_SUFFIXES)


def to_gguf_filename(name: str) -> str:
    """Canonical stored filename: `.gguf_file` -> `.gguf`."""
    if name.lower().endswith(".gguf_file"):
        return name[:-len(".gguf_file")] + ".gguf"
    return name


def scan_bundles() -> List[Dict]:
    """Single source of truth for installed GGUF models, text or multimodal.

    Capability is derived from contents: a bundle containing a main GGUF + an mmproj is
    `["text", "vision"]`, otherwise `["text"]`. Reads all three layouts:
      - models/gguf/<bundle-id>/    (current: main + optional *mmproj*)
      - models/gguf/*.gguf          (legacy flat text files)
      - models/vision/<name>/       (legacy vision bundles)
    """
    bundles: List[Dict] = []

    def add(bundle_id_: str, main: Path, mmproj: Optional[Path], legacy: bool):
        size = main.stat().st_size + (mmproj.stat().st_size if mmproj else 0)
        caps = ["text"] + (["vision"] if mmproj else [])
        bundles.append({
            "id": bundle_id_, "name": bundle_id_,
            "size": _format_file_size(size), "size_bytes": size,
            "path": str(main), "main": str(main),
            "mmproj": str(mmproj) if mmproj else None,
            "capabilities": caps, "is_vision": bool(mmproj), "legacy": legacy,
        })

    try:
        # Current layout: bundle directories under models/gguf/
        if MODELS_DIR.is_dir():
            for d in sorted(MODELS_DIR.iterdir()):
                if not d.is_dir():
                    continue
                files = [f for f in d.iterdir() if f.is_file() and is_gguf_filename(f.name)]
                # Largest non-mmproj file is the main model; smaller sidecars (draft/MTP
                # speculative GGUFs, templates) stay in the dir for ModelSpec to reference.
                mains = sorted((f for f in files if not _is_mmproj(f.name)),
                               key=lambda f: f.stat().st_size, reverse=True)
                if not mains:
                    continue
                mmprojs = sorted((f for f in files if _is_mmproj(f.name)), key=lambda f: f.name)
                add(d.name, mains[0], mmprojs[0] if mmprojs else None, False)

            # Legacy flat files directly in models/gguf/
            for f in sorted(MODELS_DIR.iterdir()):
                if f.is_file() and is_gguf_filename(f.name):
                    add(f.name, f, None, True)

        # Legacy vision bundles under models/vision/<name>/
        vision_root = MODELS_DIR.parent / "vision"
        if vision_root.is_dir():
            for d in sorted(vision_root.iterdir()):
                if not d.is_dir():
                    continue
                files = [f for f in d.iterdir() if f.is_file() and is_gguf_filename(f.name)]
                mains = sorted((f for f in files if not _is_mmproj(f.name)),
                               key=lambda f: f.stat().st_size, reverse=True)
                if not mains:
                    continue
                mmprojs = sorted((f for f in files if _is_mmproj(f.name)), key=lambda f: f.name)
                add(d.name, mains[0], mmprojs[0] if mmprojs else None, True)

        return bundles
    except Exception as e:
        logger.error(f"Error scanning GGUF bundles: {e}")
        return []


def list_local_models() -> List[Dict]:
    """All installed GGUF bundles (text and multimodal) with capabilities."""
    models = scan_bundles()
    logger.info(f"Found {len(models)} local GGUF models")
    return models


def scan_local_models() -> List[Dict]:
    """Alias for list_local_models - maintained for backward compatibility."""
    return list_local_models()


def get_models_base() -> Path:
    """Root models directory (parent of gguf/). Subdirs: gguf, vision, mlx, ..."""
    return MODELS_DIR.parent


def scan_vision_models() -> List[Dict]:
    """Installed bundles that carry an mmproj (vision-capable)."""
    return [b for b in scan_bundles() if "vision" in b["capabilities"]]

def download_model(url: str) -> Dict[str, str]:
    """
    Download a GGUF model file from a URL with streaming
    
    Args:
        url: The URL to download from (HuggingFace or direct download)
    
    Returns:
        Dictionary with download status and filename
    """
    try:
        # Extract filename from URL or generate one
        parsed_url = urlparse(url)
        filename = os.path.basename(parsed_url.path)
        
        if not filename.endswith('.gguf'):
            filename = f"model_{os.path.basename(parsed_url.path)}.gguf"
        
        file_path = MODELS_DIR / filename
        
        # Check if file already exists
        if file_path.exists():
            logger.warning(f"Model file {filename} already exists")
            return {
                "status": "exists", 
                "filename": filename,
                "message": "Model file already exists"
            }
        
        # Download with streaming
        logger.info(f"Starting download from {url}")
        response = requests.get(url, stream=True)
        response.raise_for_status()
        
        total_size = int(response.headers.get('content-length', 0))
        downloaded = 0
        
        with open(file_path, 'wb') as f:
            for chunk in response.iter_content(chunk_size=8192):
                if chunk:
                    f.write(chunk)
                    downloaded += len(chunk)
                    
                    # Log progress every 10MB
                    if downloaded % (10 * 1024 * 1024) == 0:
                        progress = (downloaded / total_size) * 100 if total_size > 0 else 0
                        logger.info(f"Download progress: {progress:.1f}% ({_format_file_size(downloaded)}/{_format_file_size(total_size)})")
        
        # Integrity check: a truncated download yields a corrupt GGUF. Delete it and fail.
        if total_size > 0 and downloaded != total_size:
            file_path.unlink(missing_ok=True)
            logger.error(f"Download incomplete for {filename}: {downloaded} bytes, expected {total_size}. Partial file deleted.")
            return {
                "status": "error",
                "filename": filename,
                "message": f"Download incomplete ({downloaded}/{total_size} bytes) — partial file deleted"
            }

        logger.info(f"Download completed: {filename} ({_format_file_size(file_path.stat().st_size)})")

        return {
            "status": "success",
            "filename": filename,
            "size": _format_file_size(file_path.stat().st_size)
        }
        
    except requests.exceptions.RequestException as e:
        logger.error(f"Download failed: {e}")
        return {
            "status": "error",
            "filename": "",
            "message": f"Download failed: {str(e)}"
        }
    except Exception as e:
        logger.error(f"Unexpected error during download: {e}")
        return {
            "status": "error",
            "filename": "",
            "message": f"Unexpected error: {str(e)}"
        }

def _format_file_size(size_bytes: int) -> str:
    """
    Format file size in human-readable format
    
    Args:
        size_bytes: File size in bytes
    
    Returns:
        Formatted string (e.g., "4.2GB")
    """
    if size_bytes == 0:
        return "0B"
    
    size_names = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    size = float(size_bytes)
    
    while size >= 1024 and i < len(size_names) - 1:
        size /= 1024
        i += 1
    
    return f"{size:.1f}{size_names[i]}"


def get_model_metadata(model_path: str) -> Dict:
    """
    Extract metadata from GGUF file
    
    Args:
        model_path: Path to GGUF model file
        
    Returns:
        Dictionary with model metadata
    """
    try:
        import struct
        
        file_path = Path(model_path)
        if not file_path.exists():
            return {"error": "File not found"}
        
        with open(file_path, 'rb') as f:
            # Read GGUF header
            magic = f.read(4)
            if magic != b'GGUF':
                return {"error": "Not a valid GGUF file"}
            
            # Read version
            version = struct.unpack('<I', f.read(4))[0]
            
            # Read tensor count and metadata count
            tensor_count = struct.unpack('<Q', f.read(8))[0]
            metadata_count = struct.unpack('<Q', f.read(8))[0]
            
            metadata = {
                "valid": True,
                "version": version,
                "tensor_count": tensor_count,
                "metadata_count": metadata_count,
                "file_size": file_path.stat().st_size,
                "file_size_human": _format_file_size(file_path.stat().st_size)
            }
            
            # Try to read some basic metadata (simplified)
            # In a real implementation, you would parse the actual metadata
            try:
                # This is a simplified approach - real GGUF parsing would be more complex
                metadata.update({
                    "format": "GGUF",
                    "note": "Basic metadata extracted. Full parsing requires GGUF library."
                })
            except:
                metadata["note"] = "Could not extract detailed metadata"
            
            return metadata
            
    except Exception as e:
        logger.error(f"Error extracting GGUF metadata from {model_path}: {e}")
        return {
            "error": f"Failed to extract metadata: {str(e)}",
            "valid": False
        }


def validate_gguf_file(file_path: str) -> Dict:
    """
    Validate GGUF file integrity and basic structure
    
    Args:
        file_path: Path to GGUF model file
        
    Returns:
        Validation result dictionary
    """
    try:
        import struct
        
        path = Path(file_path)
        if not path.exists():
            return {"valid": False, "error": "File not found"}
        
        if not path.is_file():
            return {"valid": False, "error": "Not a file"}
        
        # Check file size
        file_size = path.stat().st_size
        if file_size < 100:  # Minimum GGUF file size
            return {"valid": False, "error": "File too small to be a valid GGUF"}
        
        # Check GGUF magic bytes
        with open(file_path, 'rb') as f:
            magic = f.read(4)
            if magic != b'GGUF':
                return {"valid": False, "error": "Not a valid GGUF file (invalid magic bytes)"}
        
        return {
            "valid": True,
            "file_size": file_size,
            "file_size_human": _format_file_size(file_size),
            "message": "GGUF file appears valid"
        }
        
    except Exception as e:
        logger.error(f"Error validating GGUF file {file_path}: {e}")
        return {
            "valid": False,
            "error": f"Validation failed: {str(e)}"
        }


def delete_vision_model(model_name: str) -> Dict:
    """Delete a vision bundle directory (models/vision/<name>/) with its main GGUF + mmproj."""
    target = get_models_base() / "vision" / model_name
    if not target.exists() or not target.is_dir():
        return {"status": "error", "message": f"Vision model {model_name} not found"}
    import shutil
    shutil.rmtree(target)
    logger.info(f"Deleted vision model: {model_name}")
    return {"status": "success", "message": f"Vision model {model_name} deleted successfully"}


def delete_local_model(model_name: str) -> Dict:
    """
    Delete local GGUF model with validation
    
    Args:
        model_name: Name of model file to delete
        
    Returns:
        Dictionary with deletion status
    """
    try:
        # Bundle directory under models/gguf/<id>/ (current layout) — delete the whole folder.
        bundle_dir = MODELS_DIR / model_name.removesuffix('.gguf')
        if bundle_dir.is_dir():
            shutil.rmtree(bundle_dir)
            logger.info(f"Deleted GGUF bundle: {model_name}")
            return {"status": "success", "message": f"Model {model_name} deleted successfully"}

        # Legacy vision bundle folder.
        vision_dir = MODELS_DIR.parent / "vision" / model_name.removesuffix('.gguf')
        if vision_dir.is_dir():
            shutil.rmtree(vision_dir)
            logger.info(f"Deleted vision bundle: {model_name}")
            return {"status": "success", "message": f"Model {model_name} deleted successfully"}

        # Ensure .gguf extension
        if not model_name.endswith('.gguf'):
            model_name = f"{model_name}.gguf"

        file_path = MODELS_DIR / model_name
        
        if not file_path.exists():
            return {
                "status": "error",
                "message": f"Model {model_name} not found"
            }
        
        # Check if file is a GGUF file
        validation = validate_gguf_file(str(file_path))
        if not validation.get("valid", False):
            return {
                "status": "error", 
                "message": f"File {model_name} is not a valid GGUF file"
            }
        
        # Delete the file
        file_path.unlink()
        
        logger.info(f"Deleted model: {model_name}")
        
        return {
            "status": "success",
            "message": f"Model {model_name} deleted successfully"
        }
        
    except Exception as e:
        logger.error(f"Error deleting model {model_name}: {e}")
        return {
            "status": "error",
            "message": f"Failed to delete model: {str(e)}"
        }
