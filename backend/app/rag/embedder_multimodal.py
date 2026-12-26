"""
SigLIP2 embedder for multimodal latent retrieval.

One lazy-loaded SigLIP2 model (`google/siglip2-base-patch16-naflex`) serves both sides of the
shared 768-d latent space, running the ONNX conversion on `onnxruntime` + `tokenizers`:
  - `embed_text_multimodal` — short text units (≤~50 words) / captions + the query.
  - `embed_image` — images, for cross-modal search (a SigLIP text query finds matching images).

SigLIP is contrastive: strong on short self-contained units, weak on long passages.
Deep long-context text search stays on granite-embedding (`embedder.py`). Graceful if
onnxruntime/tokenizers are missing. Model files (~477 MB int8) download into
`<data_dir>/cache/siglip2` (startup prewarm, or first use).
"""
import hashlib
import io
import logging
import math
import os
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MODEL_ID = "google/siglip2-base-patch16-naflex"
DIM = 768  # matches vector_store_multimodal._DIM
_PATCH_SIZE = 16
_MAX_PATCHES = 576  # NaFlex patch budget validated by the ONNX export
_TEXT_MAX_LEN = 64  # SigLIP2 fixed text length (padded, no attention mask)
_PAD_ID = 0

# Pinned ONNX export of the same Google checkpoint (revision b53b807d...), validated at
# cosine >= 0.999 vs PyTorch. Pin revision + sha256 so a repo change can't swap the model.
_REPO = "coalaura/siglip2-base-patch16-naflex-ONNX"
_REVISION = "2e7cf45ce66dc35949ca44d61207826641ed5827"
_TOKENIZER = ("tokenizer.json", "58a1696e79c9d97937389ed116f552a15c84811d7b8023918b86f4bc5775b1b0", 34356304)
_VARIANTS: dict[str, dict[str, tuple[tuple[str, str, int], ...]]] = {
    "int8": {
        "text": (
            ("onnx/text_model_int8.onnx", "e44087163914b7c4ea536fdb457983c04586de53d990f934056245f769fc1316", 216401),
            ("onnx/text_model_int8.onnx_data", "07a9bd04bab8bff9c7962b40a929742267ea898c68eb0b5ac91af1974816333e", 319779840),
        ),
        "vision": (
            ("onnx/vision_model_int8.onnx", "de06bfaf5bad8f3190d130a8d85ae1445384ae90c943b9384dc39a0e75d8a946", 210854),
            ("onnx/vision_model_int8.onnx_data", "18666916a9cac8c335308b74f32545760ce64f0ed06a9187b71070a07af34be0", 143459328),
        ),
    },
    "fp32": {
        "text": (
            ("onnx/text_model.onnx", "529537c9035aad9b5c7d568a9dd21be4474558684521f545d91fe8df3e4376b1", 196732),
            ("onnx/text_model.onnx_data", "4c5ee0f10a369ad19f0268394eef245403b39d6561234543fb9937a3366f3eaf", 1129214976),
        ),
        "vision": (
            ("onnx/vision_model.onnx", "e402a9561337c8aa4b7c9f21f1004fa1a202bb171a2c89c5e3f71f83ea031a5c", 181304),
            ("onnx/vision_model.onnx_data", "5f95f5b63f7720dac5d9d50c86e925dd79540f961c0bd92f2bf0d8cc21854487", 371721216),
        ),
    },
}

_lock = threading.Lock()
_loaded = False
_text_session: Any = None
_vision_session: Any = None
_tokenizer: Any = None
_verified: set[str] = set()


def _configured_model() -> str:
    try:
        from app.core.config_manager import get_config
        return (get_config().rag.multimodal.vision_model or MODEL_ID).strip()
    except Exception:
        return MODEL_ID


def _supported_model() -> bool:
    return _configured_model() in (MODEL_ID, _REPO)


def _variant() -> str:
    v = (os.environ.get("SIGLIP2_VARIANT") or "int8").strip().lower()
    return v if v in _VARIANTS else "int8"


def _cache_dir() -> Path:
    env = os.environ.get("SIGLIP2_CACHE_PATH", "").strip()
    if env:
        return Path(env)
    from app.core.config_manager import get_data_dir
    return Path(get_data_dir()) / "cache" / "siglip2"


def _offline() -> bool:
    for var in ("SIGLIP2_LOCAL_FILES_ONLY", "HF_HUB_OFFLINE"):
        if os.environ.get(var, "").strip().lower() in ("1", "true", "yes"):
            return True
    return False


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _all_files() -> tuple[tuple[str, str, int], ...]:
    var = _VARIANTS[_variant()]
    return (_TOKENIZER, *var["text"], *var["vision"])


def model_cached() -> bool:
    """True when every manifest file is present with the expected size (no hashing)."""
    cache = _cache_dir()
    for rel, _sha, size in _all_files():
        p = cache / rel
        try:
            if not p.is_file() or p.stat().st_size != size:
                return False
        except OSError:
            return False
    return True


def _ensure_file(rel: str, sha: str, size: int, cache: Path, offline: bool) -> Path:
    local = cache / rel
    key = str(local)
    if key not in _verified:
        if local.is_file() and local.stat().st_size == size and _sha256(local) == sha:
            _verified.add(key)
            return local
        if offline:
            raise RuntimeError(f"SigLIP2 model file missing offline: {local}")
        if local.is_file():
            logger.warning("SigLIP2: checksum/size mismatch on %s — re-downloading", local)
            local.unlink()
        from huggingface_hub import hf_hub_download
        local = Path(hf_hub_download(
            repo_id=_REPO, filename=rel, revision=_REVISION, local_dir=str(cache),
        ))
        if not local.is_file():
            raise RuntimeError(f"SigLIP2 download missing after fetch: {local}")
        if local.stat().st_size != size or _sha256(local) != sha:
            local.unlink(missing_ok=True)
            raise RuntimeError(f"SigLIP2 checksum mismatch after download: {rel}")
        _verified.add(key)
    return local


def prewarm() -> bool:
    """Download SigLIP2 files without creating ONNX sessions (no idle RAM)."""
    if _loaded or model_cached():
        return True
    with _lock:
        if _loaded or model_cached():
            return True
        cache = _cache_dir()
        cache.mkdir(parents=True, exist_ok=True)
        offline = _offline()
        for entry in _all_files():
            _ensure_file(*entry, cache, offline)
    return True


def _load() -> None:
    """Lazy-load SigLIP2 ONNX sessions + tokenizer once (shared by text & image embedding)."""
    global _loaded, _text_session, _vision_session, _tokenizer
    if _loaded:
        return
    with _lock:
        if _loaded:
            return
        model = _configured_model()
        if not _supported_model():
            raise RuntimeError(f"SigLIP2 ONNX supports {MODEL_ID!r} only (configured: {model!r})")
        import numpy as np  # noqa: F401  (fail early if deps missing)
        import onnxruntime as ort
        from tokenizers import Tokenizer

        cache = _cache_dir()
        cache.mkdir(parents=True, exist_ok=True)
        offline = _offline()
        variant = _variant()
        logger.info("Loading SigLIP2 ONNX (%s) from %s ...", variant, cache)
        tok_path = _ensure_file(*_TOKENIZER, cache, offline)
        text_paths = [_ensure_file(*e, cache, offline) for e in _VARIANTS[variant]["text"]]
        vision_paths = [_ensure_file(*e, cache, offline) for e in _VARIANTS[variant]["vision"]]

        opts = ort.SessionOptions()
        try:
            opts.intra_op_num_threads = max(1, int(os.environ.get("SIGLIP2_THREADS", "") or min(4, os.cpu_count() or 1)))
        except (TypeError, ValueError):
            opts.intra_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

        _tokenizer = Tokenizer.from_file(str(tok_path))
        _text_session = ort.InferenceSession(str(text_paths[0]), sess_options=opts, providers=["CPUExecutionProvider"])
        _vision_session = ort.InferenceSession(str(vision_paths[0]), sess_options=opts, providers=["CPUExecutionProvider"])
        _loaded = True
        logger.info("SigLIP2 ONNX ready")


def _normalize(vectors) -> list[list[float]]:
    import numpy as np
    arr = np.asarray(vectors, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    if arr.shape[-1] != DIM:
        raise RuntimeError(f"SigLIP2 embedding dim {arr.shape[-1]} != expected {DIM}")
    norms = np.linalg.norm(arr, axis=-1, keepdims=True)
    arr = arr / np.maximum(norms, 1e-12)
    return arr.astype(np.float32).tolist()


def embed_text_multimodal(texts: list[str]) -> list[list[float]]:
    """Embed short texts (chunks/captions/query) into 768-dim SigLIP vectors."""
    if not texts:
        return []
    _load()
    import numpy as np
    encodings = _tokenizer.encode_batch([str(t or "") for t in texts])
    ids = np.full((len(encodings), _TEXT_MAX_LEN), _PAD_ID, dtype=np.int64)
    for i, enc in enumerate(encodings):
        seq = list(enc.ids or [])[:_TEXT_MAX_LEN]
        ids[i, :len(seq)] = seq
    # SigLIP2 attends to its fixed-length padding tokens — pass input_ids only, no attention mask.
    out = _text_session.run(None, {"input_ids": ids})[0]
    return _normalize(out)


def _target_size(height: int, width: int) -> tuple[int, int]:
    """Port of transformers `get_image_size_for_max_num_patches` (aspect-preserving grid)."""
    eps = 1e-5

    def scaled(scale: float, size: int) -> int:
        s = math.ceil(size * scale / _PATCH_SIZE) * _PATCH_SIZE
        return int(max(_PATCH_SIZE, s))

    lo, hi = eps / 10, 100.0
    while hi - lo >= eps:
        mid = (lo + hi) / 2
        th, tw = scaled(mid, height), scaled(mid, width)
        if (th // _PATCH_SIZE) * (tw // _PATCH_SIZE) <= _MAX_PATCHES:
            lo = mid
        else:
            hi = mid
    return scaled(lo, height), scaled(lo, width)


def _preprocess_image(img) -> tuple[Any, Any, Any]:
    """NaFlex preprocessing (port of transformers Siglip2ImageProcessor) → inputs dict."""
    import numpy as np
    from PIL import Image

    if not isinstance(img, Image.Image):
        if isinstance(img, str):
            with Image.open(img) as im:
                img = im.convert("RGB")
        elif isinstance(img, (bytes, bytearray)):
            img = Image.open(io.BytesIO(img)).convert("RGB")
        else:
            img = img.convert("RGB")
    else:
        img = img.convert("RGB")

    th, tw = _target_size(img.height, img.width)
    resized = img.resize((tw, th), resample=Image.BILINEAR)
    arr = np.asarray(resized, dtype=np.float32) * np.float32(1.0 / 255.0)
    arr = (arr - 0.5) / 0.5
    ph, pw = th // _PATCH_SIZE, tw // _PATCH_SIZE
    patches = (
        arr.reshape(ph, _PATCH_SIZE, pw, _PATCH_SIZE, 3)
        .transpose(0, 2, 1, 3, 4)
        .reshape(ph * pw, _PATCH_SIZE * _PATCH_SIZE * 3)
    )
    pixel_values = np.zeros((_MAX_PATCHES, patches.shape[1]), dtype=np.float32)
    pixel_values[: patches.shape[0]] = patches
    attention_mask = np.zeros((_MAX_PATCHES,), dtype=np.int64)
    attention_mask[: patches.shape[0]] = 1
    spatial_shapes = np.array([ph, pw], dtype=np.int64)
    return pixel_values, attention_mask, spatial_shapes


def embed_image(images: list) -> list[list[float]]:
    """Embed images (PIL Images, file paths, or bytes) into 768-dim vectors, one per input."""
    if not images:
        return []
    _load()
    out: list[list[float]] = []
    for img in images:
        pv, mask, spatial = _preprocess_image(img)
        emb = _vision_session.run(None, {
            "pixel_values": pv[None, :, :],
            "pixel_attention_mask": mask[None, :],
            "spatial_shapes": spatial[None, :],
        })[0]
        out.extend(_normalize(emb))
    return out


def is_available() -> bool:
    """True if onnxruntime + tokenizers + PIL + numpy are importable and the model is supported."""
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
        import tokenizers  # noqa: F401
        from PIL import Image  # noqa: F401
    except Exception:
        return False
    if not _supported_model():
        logger.warning("SigLIP2 ONNX supports %s only (configured: %s) — multimodal retrieval disabled",
                       MODEL_ID, _configured_model())
        return False
    return True


def multimodal_enabled() -> bool:
    """RAG multimodal pipeline active: RAG enabled AND SigLIP embedder available.

    Single source of truth for the planner/retrieval/ingestion gates. When SigLIP isn't
    installed the pipeline auto-falls back to granite-embedding text-only.
    """
    if not is_available():
        return False
    try:
        from app.core.config_manager import get_config
        return bool(get_config().rag.enabled)
    except Exception:
        return False
