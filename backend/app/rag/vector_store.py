"""
LanceDB vector store with hybrid search and metadata filtering.

Provides per-user tables with LanceModel schema, CRUD operations,
and hybrid search (vector ANN + full-text) fused via Reciprocal Rank Fusion.
"""

import os
import logging
from typing import Any

# Lazy lancedb import — RAG degrades gracefully when lancedb isn't installed,
# instead of crashing every RAG path at module import time.
try:
    import lancedb
    from lancedb.pydantic import LanceModel, Vector
    _LANCE_OK = True
except ImportError:  # pragma: no cover
    lancedb = None
    LanceModel = None
    Vector = None
    _LANCE_OK = False

logger = logging.getLogger(__name__)

# ── Schema ──────────────────────────────────────────────────────────────


if _LANCE_OK:
    class ChunkModel(LanceModel):
        """A single chunk stored in LanceDB."""

        chunk_id: str
        text: str
        vector: Vector(384)
        file_id: str
        conversation_id: str | None = None
        user_id: int
        year: int | None = None
        uploaded_at: str | None = None
        file_name: str | None = None
        chunk_index: int | None = None
else:
    ChunkModel = None


# ── Connection ──────────────────────────────────────────────────────────

_db: Any = None


def _get_db() -> Any:
    global _db
    if not _LANCE_OK:
        logger.warning("lancedb not installed — RAG vector store disabled")
        raise RuntimeError("lancedb not installed")
    if _db is not None:
        return _db
    from app.core.config_manager import get_data_dir
    default_path = os.path.join(str(get_data_dir()), "vectors")
    path = os.environ.get("LANCE_DB_PATH", default_path)
    os.makedirs(path, exist_ok=True)
    _db = lancedb.connect(path)
    logger.info("LanceDB connected at %s", path)
    return _db


def _table_name(user_id: int) -> str:
    return f"chunks_{user_id}"


def _get_table(user_id: int) -> Any:
    db = _get_db()
    name = _table_name(user_id)
    try:
        return db.open_table(name)
    except Exception:
        logger.info("Creating table %s for user %d", name, user_id)
        return db.create_table(name, schema=ChunkModel)


# ── Embedder metadata gate ──────────────────────────────────────────────
#
# Vectors from different embedding models are not comparable even at the same dim.
# A small sidecar records which embedder built each table so a model swap can't
# silently score old vectors against new queries.

_WARNED_TABLES: set[str] = set()


def _index_meta_path() -> str:
    from app.core.config_manager import get_data_dir
    default_path = os.path.join(str(get_data_dir()), "vectors")
    path = os.environ.get("LANCE_DB_PATH", default_path)
    os.makedirs(path, exist_ok=True)
    return os.path.join(path, "index_meta.json")


def _read_index_meta() -> dict[str, str]:
    import json
    try:
        with open(_index_meta_path()) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_index_model(table_name: str, model_name: str) -> None:
    import json
    meta = _read_index_meta()
    meta[table_name] = model_name
    try:
        with open(_index_meta_path(), "w") as f:
            json.dump(meta, f)
    except Exception as exc:
        logger.warning("Could not write index metadata: %s", exc)


def _warn_once(table_name: str, msg: str, *args: Any) -> None:
    if table_name not in _WARNED_TABLES:
        _WARNED_TABLES.add(table_name)
        logger.warning(msg, *args)


def _vector_leg_allowed(table: Any, table_name: str) -> bool:
    """False when the table was built with a different (or unknown) embedder."""
    from app.rag.embedder import get_embedding_model_name

    current = get_embedding_model_name()
    recorded = _read_index_meta().get(table_name)
    if recorded == current:
        return True
    if recorded is None:
        try:
            if table.count_rows() == 0:
                return True
        except Exception:
            pass
        _warn_once(
            table_name,
            "Index %s has no embedder metadata (legacy index built with an unknown/superseded "
            "model) — re-index required; skipping vector search",
            table_name,
        )
        return False
    _warn_once(
        table_name,
        "Index %s was built with %s but the current embedding model is %s — re-index "
        "required; skipping vector search",
        table_name,
        recorded,
        current,
    )
    return False


# ── Public API ──────────────────────────────────────────────────────────


def _ensure_indexes(table: Any) -> None:
    """Idempotently build search indexes so queries aren't linear scans.

    Best-effort: each index is guarded by ``list_indices()`` and wrapped in its
    own try/except so a missing/unsupported index never breaks ingestion.
    """
    try:
        existing = {getattr(idx, "name", None) for idx in table.list_indices()}
    except Exception:
        existing = set()

    # Full-text (BM25) index — required for the FTS half of hybrid search.
    if "text_idx" not in existing:
        try:
            table.create_fts_index("text", name="text_idx")
        except Exception as exc:
            logger.warning("Could not create FTS index: %s", exc)

    # Scalar indexes on common filter fields (string fields quoted in filters).
    for col in ("file_id", "conversation_id"):
        name = f"{col}_idx"
        if name not in existing:
            try:
                table.create_scalar_index(col, index_type="BTREE", name=name)
            except Exception as exc:
                logger.warning("Could not create scalar index on %s: %s", col, exc)

    # Vector index (IVF-PQ) — only once there's enough data (LanceDB needs a
    # minimum row count to build an IVF index; avoid failing on small tables).
    if "vector_idx" not in existing:
        try:
            if table.count_rows() > 256:
                table.create_index(metric="cosine", index_type="IVF_PQ", name="vector_idx")
        except Exception as exc:
            logger.warning("Could not create vector index: %s", exc)


def insert_chunks(records: list[dict[str, Any]], user_id: int) -> int:
    """Insert chunk records into the user's LanceDB table.

    Parameters
    ----------
    records : list[dict]
        Each dict must contain at least ``text`` and ``vector``.
        All other ``ChunkModel`` fields are optional.
    user_id : int
        Owner of the table.

    Returns
    -------
    int
        Number of records inserted.
    """
    if not _LANCE_OK:
        logger.warning("lancedb not installed — skipping chunk insert")
        return 0
    try:
        from app.rag.embedder import get_embedding_model_name
        table = _get_table(user_id)
        table_name = _table_name(user_id)
        current_model = get_embedding_model_name()
        recorded = _read_index_meta().get(table_name)
        try:
            is_empty = table.count_rows() == 0
        except Exception:
            is_empty = False
        if is_empty:
            _write_index_model(table_name, current_model)
        elif recorded is not None and recorded != current_model:
            _warn_once(
                table_name,
                "Index %s was built with %s but the current embedding model is %s — "
                "re-index required; new chunks are not comparable with old ones",
                table_name,
                recorded,
                current_model,
            )
        table.add(records)
        _ensure_indexes(table)
        logger.info("Inserted %d chunks for user %d", len(records), user_id)
        return len(records)
    except RuntimeError as exc:  # lancedb missing
        logger.warning("RAG insert skipped: %s", exc)
        return 0
    except Exception as exc:
        logger.warning("Chunk insert failed: %s", exc)
        return 0


def delete_file_chunks(file_id: str, user_id: int) -> int:
    """Remove all chunks belonging to a specific file."""
    if not _LANCE_OK:
        logger.warning("lancedb not installed — skipping chunk delete")
        return 0
    try:
        table = _get_table(user_id)
        result = table.delete(f"file_id = '{file_id}'")
        logger.info("Deleted chunks for file %s (user %d)", file_id, user_id)
        return result
    except RuntimeError as exc:
        logger.warning("RAG delete skipped: %s", exc)
        return 0
    except Exception as exc:
        logger.warning("Chunk delete failed: %s", exc)
        return 0


def hybrid_search(
    query_vector: list[float],
    query_text: str,
    filters: dict[str, Any] | None = None,
    user_id: int = 1,
    top_k: int = 20,
    conversation_id: str | None = None,
) -> list[dict[str, Any]]:
    """Hybrid vector + full-text search with optional metadata filters.

    Uses LanceDB's built-in vector ANN and FTS, then merges via RRF.

    Parameters
    ----------
    query_vector : list[float]
        384-dim query embedding from ``embedder.embed_query()``.
    query_text : str
        Raw user query for FTS keyword matching.
    filters : dict or None
        Metadata filters to apply via ``.where()``.
    user_id : int
        Table owner.
    top_k : int
        Number of results to return after RRF fusion.
    conversation_id : str or None
        When provided, restrict retrieval to chunks scoped to this conversation.

    Returns
    -------
    list[dict]
        Each dict matches ``ChunkModel`` fields plus a ``_score`` key.
    """
    if not _LANCE_OK:
        logger.warning("lancedb not installed — RAG retrieval disabled")
        return []
    try:
        table = _get_table(user_id)
    except RuntimeError as exc:
        logger.warning("RAG search skipped: %s", exc)
        return []
    except Exception as exc:
        logger.warning("RAG search failed to open table: %s", exc)
        return []

    if conversation_id:
        filters = dict(filters or {})
        filters["conversation_id"] = conversation_id

    # --- Vector search ---
    if _vector_leg_allowed(table, _table_name(user_id)):
        vec_query = table.search(query_vector).metric("cosine")
        if filters:
            vec_query = vec_query.where(_build_where(filters))
        try:
            vec_results = vec_query.limit(top_k * 2).to_list()
        except Exception:
            vec_results = []
    else:
        vec_results = []

    # --- Full-text search ---
    try:
        fts_query = table.search(query_text).fts("text")
        if filters:
            fts_query = fts_query.where(_build_where(filters))
        fts_results = fts_query.limit(top_k * 2).to_list()
    except Exception:
        fts_results = []

    # --- RRF merge ---
    return _rrf_merge(vec_results, fts_results, top_k)


def _build_where(filters: dict[str, Any]) -> str:
    """Convert a filter dict to a LanceDB ``.where()`` expression string.

    Supports:
        ``{"year": 2024}``                   → ``year = 2024``
        ``{"year": [2022, 2024]}``           → ``year IN (2022, 2024)``
        ``{"uploaded_at": {"gte": "2026-01-01"}}`` → ``uploaded_at >= '2026-01-01'``
    """
    clauses: list[str] = []
    for field, value in filters.items():
        if isinstance(value, dict):
            for op, val in value.items():
                sql_op = {"gte": ">=", "gt": ">", "lte": "<=", "lt": "<"}.get(op, "=")
                clauses.append(f"{field} {sql_op} '{val}'")
        elif isinstance(value, list):
            formatted = ", ".join(str(v) for v in value)
            clauses.append(f"{field} IN ({formatted})")
        elif isinstance(value, str):
            clauses.append(f"{field} = '{value}'")
        else:
            clauses.append(f"{field} = {value}")
    return " AND ".join(clauses)


def _rrf_merge(
    vec_results: list[dict],
    fts_results: list[dict],
    top_k: int,
    k: int = 60,
) -> list[dict[str, Any]]:
    """Reciprocal Rank Fusion."""
    scores: dict[str, float] = {}

    for rank, doc in enumerate(vec_results):
        cid = doc.get("chunk_id", doc.get("_id", str(id(doc))))
        scores[cid] = scores.get(cid, 0) + 1 / (k + rank + 1)
        doc["_score"] = 0.0

    for rank, doc in enumerate(fts_results):
        cid = doc.get("chunk_id", doc.get("_id", str(id(doc))))
        scores[cid] = scores.get(cid, 0) + 1 / (k + rank + 1)

    # Merge scores back and sort.
    seen: dict[str, dict] = {}
    for doc in vec_results + fts_results:
        cid = doc.get("chunk_id", doc.get("_id", str(id(doc))))
        if cid not in seen:
            seen[cid] = dict(doc)
            seen[cid]["_score"] = scores.get(cid, 0)

    ranked = sorted(seen.values(), key=lambda x: x["_score"], reverse=True)
    return ranked[:top_k]
