"""
Embedding wrapper around fastembed.
Downloads and caches the multilingual embedder ONNX model on first use.

Default model: ibm-granite/granite-embedding-97m-multilingual-r2 (384d, 200+ languages).
It is not in fastembed's built-in registry, so it is registered once per process via
TextEmbedding.add_custom_model().
"""

import os
import logging
from typing import Any

from app.core.config_manager import DEFAULT_EMBEDDING_MODEL

logger = logging.getLogger(__name__)

_model = None
_REGISTERED = False

GRANITE_MODEL = DEFAULT_EMBEDDING_MODEL


def _register_custom_models() -> None:
    """Register embedders missing from fastembed's built-in registry (idempotent)."""
    global _REGISTERED
    if _REGISTERED:
        return
    from fastembed import TextEmbedding
    from fastembed.common.model_description import ModelSource, PoolingType

    if not any(
        m.model.lower() == GRANITE_MODEL.lower()
        for m in TextEmbedding.list_supported_models()
    ):
        try:
            TextEmbedding.add_custom_model(
                model=GRANITE_MODEL,
                pooling=PoolingType.CLS,
                normalization=True,
                sources=ModelSource(hf=GRANITE_MODEL),
                dim=384,
                model_file="onnx/model_quint8_avx2.onnx",
                description="Granite 97M multilingual R2 (384d, 200+ languages)",
                license="apache-2.0",
                size_in_gb=0.1,
            )
        except ValueError:
            pass  # already registered concurrently (thread/reload)
    _REGISTERED = True


def get_embedding_model_name() -> str:
    """Configured embedding model name (falls back to the default multilingual model)."""
    from app.core.config_manager import get_config, DEFAULT_EMBEDDING_MODEL
    try:
        return get_config().rag.embedding_model or DEFAULT_EMBEDDING_MODEL
    except Exception:
        return DEFAULT_EMBEDDING_MODEL


def _local_files_only() -> bool:
    if os.environ.get("FASTEMBED_LOCAL_FILES_ONLY", "").lower() in ("1", "true", "yes"):
        return True
    return os.environ.get("HF_HUB_OFFLINE", "") == "1"


def _get_model():
    """Lazy-load the embedding model (cached after first call)."""
    global _model
    if _model is not None:
        return _model

    from fastembed import TextEmbedding

    from app.core.config_manager import get_data_dir

    _register_custom_models()
    model_name = get_embedding_model_name()

    default_cache = os.path.join(str(get_data_dir()), "cache", "fastembed")
    cache_dir = os.environ.get("FASTEMBED_CACHE_PATH", default_cache)
    os.makedirs(cache_dir, exist_ok=True)
    logger.info("Loading embedding model %s ...", model_name)
    kwargs: dict[str, Any] = {"cache_dir": cache_dir}
    if _local_files_only():
        kwargs["local_files_only"] = True
    _model = TextEmbedding(model_name, **kwargs)
    logger.info("Embedding model ready")
    return _model


def embed_text(texts: list[str]) -> list[list[float]]:
    """Embed a list of document chunks.

    Parameters
    ----------
    texts : list[str]
        Chunk strings to embed.

    Returns
    -------
    list[list[float]]
        384-dim vectors, one per input text.
    """
    model = _get_model()
    return list(model.embed(texts))


def embed_query(query: str) -> list[float]:
    """Embed a single user query string.

    Returns
    -------
    list[float]
        Single 384-dim vector.
    """
    model = _get_model()
    return list(model.query_embed(query))[0]
