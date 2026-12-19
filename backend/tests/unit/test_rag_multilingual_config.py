"""
Hermetic tests for the multilingual RAG defaults:
- config defaults / single-source constants
- custom embedder registration via TextEmbedding.add_custom_model (fake fastembed)
- re-index gate helpers in vector_store (no lancedb needed)

Run directly: python3 tests/unit/test_rag_multilingual_config.py
"""
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


_SAVED_MODULES: dict = {}


def _install_fake_fastembed(add_fn, supported=None):
    for name in ("fastembed", "fastembed.common", "fastembed.common.model_description"):
        if name not in _SAVED_MODULES:
            _SAVED_MODULES[name] = sys.modules.get(name)

    class FakePoolingType:
        CLS = "CLS"
        MEAN = "MEAN"

    class FakeModelSource:
        def __init__(self, hf=None):
            self.hf = hf

    fe = types.ModuleType("fastembed")

    class FakeTextEmbedding:
        @classmethod
        def list_supported_models(cls):
            return list(supported or [])

        add_custom_model = staticmethod(add_fn)

    fe.TextEmbedding = FakeTextEmbedding
    common = types.ModuleType("fastembed.common")
    md = types.ModuleType("fastembed.common.model_description")
    md.ModelSource = FakeModelSource
    md.PoolingType = FakePoolingType
    common.model_description = md
    fe.common = common
    sys.modules["fastembed"] = fe
    sys.modules["fastembed.common"] = common
    sys.modules["fastembed.common.model_description"] = md


def _remove_fake_fastembed():
    for name in ("fastembed", "fastembed.common", "fastembed.common.model_description"):
        prev = _SAVED_MODULES.pop(name, None)
        if prev is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = prev


def test_config_defaults():
    from app.core.config_manager import (
        DEFAULT_EMBEDDING_MODEL,
        DEFAULT_RERANKER_MODEL,
        RAGConfig,
    )
    cfg = RAGConfig()
    assert DEFAULT_EMBEDDING_MODEL == "ibm-granite/granite-embedding-97m-multilingual-r2"
    assert DEFAULT_RERANKER_MODEL == "ms-marco-MultiBERT-L-12"
    assert cfg.embedding_model == DEFAULT_EMBEDDING_MODEL
    assert cfg.reranker_model == DEFAULT_RERANKER_MODEL
    from app.rag import embedder
    assert embedder.GRANITE_MODEL == DEFAULT_EMBEDDING_MODEL


def test_register_custom_model_once():
    import app.rag.embedder as embedder

    calls = []

    def fake_add(**kwargs):
        calls.append(kwargs)

    embedder._REGISTERED = False
    _install_fake_fastembed(fake_add)
    try:
        embedder._register_custom_models()
        embedder._register_custom_models()
    finally:
        _remove_fake_fastembed()

    assert len(calls) == 1, f"expected 1 registration, got {len(calls)}"
    kw = calls[0]
    assert kw["model"] == embedder.GRANITE_MODEL
    assert kw["pooling"] == "CLS"
    assert kw["normalization"] is True
    assert kw["dim"] == 384
    assert kw["model_file"] == "onnx/model_quint8_avx2.onnx"
    assert kw["sources"].hf == embedder.GRANITE_MODEL
    assert embedder._REGISTERED is True


def test_register_swallows_duplicate_value_error():
    import app.rag.embedder as embedder

    calls = []

    def fake_add(**kwargs):
        calls.append(kwargs)
        raise ValueError("already registered")

    embedder._REGISTERED = False
    _install_fake_fastembed(fake_add)
    try:
        embedder._register_custom_models()  # must not raise
    finally:
        _remove_fake_fastembed()

    assert len(calls) == 1
    assert embedder._REGISTERED is True


def test_register_skips_when_already_supported():
    import app.rag.embedder as embedder

    calls = []

    def fake_add(**kwargs):
        calls.append(kwargs)

    supported = [types.SimpleNamespace(model=embedder.GRANITE_MODEL)]
    embedder._REGISTERED = False
    _install_fake_fastembed(fake_add, supported=supported)
    try:
        embedder._register_custom_models()
    finally:
        _remove_fake_fastembed()

    assert calls == []
    assert embedder._REGISTERED is True


def test_vector_leg_reindex_gate():
    import app.rag.embedder as embedder
    import app.rag.vector_store as vs

    tmp = tempfile.mkdtemp(prefix="rag_meta_test_")
    old_env = os.environ.get("LANCE_DB_PATH")
    old_getter = embedder.get_embedding_model_name
    os.environ["LANCE_DB_PATH"] = tmp
    vs._WARNED_TABLES.clear()
    embedder.get_embedding_model_name = lambda: "granite-x"
    try:
        class FakeTable:
            def __init__(self, rows):
                self._rows = rows

            def count_rows(self):
                return self._rows

        table_name = "chunks_1"

        # Empty table, no metadata → allowed (fresh index)
        assert vs._vector_leg_allowed(FakeTable(0), table_name) is True

        # Legacy non-empty table, no metadata → blocked
        assert vs._vector_leg_allowed(FakeTable(5), table_name) is False

        # Recorded current model → allowed
        vs._write_index_model(table_name, "granite-x")
        assert vs._read_index_meta()[table_name] == "granite-x"
        assert vs._vector_leg_allowed(FakeTable(5), table_name) is True

        # Recorded different model → blocked
        vs._write_index_model(table_name, "BAAI/bge-small-en-v1.5")
        assert vs._vector_leg_allowed(FakeTable(5), table_name) is False
    finally:
        embedder.get_embedding_model_name = old_getter
        if old_env is None:
            os.environ.pop("LANCE_DB_PATH", None)
        else:
            os.environ["LANCE_DB_PATH"] = old_env
        vs._WARNED_TABLES.clear()


if __name__ == "__main__":
    test_config_defaults()
    test_register_custom_model_once()
    test_register_swallows_duplicate_value_error()
    test_register_skips_when_already_supported()
    test_vector_leg_reindex_gate()
    print("rag-multilingual-config-tests-ok")
