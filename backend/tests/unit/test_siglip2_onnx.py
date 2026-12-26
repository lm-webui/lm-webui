"""SigLIP2 NaFlex ONNX embedder: manifest sanity, NaFlex preprocessor parity, wiring.

Run: python backend/tests/unit/test_siglip2_onnx.py  (no pytest required)
Model-dependent parity checks skip cleanly when the ONNX files aren't cached.
"""
import os
import sys
import types
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.rag import embedder_multimodal as mm  # noqa: E402
from app.rag import vector_store_multimodal as vs  # noqa: E402


# ── Manifest sanity ───────────────────────────────────────────────────────

def test_manifest_pinned_and_consistent():
    assert len(mm._REVISION) == 40 and all(c in "0123456789abcdef" for c in mm._REVISION)
    assert mm.DIM == vs._DIM == 768
    for variant, groups in mm._VARIANTS.items():
        for kind in ("text", "vision"):
            assert groups[kind], (variant, kind)
            for rel, sha, size in groups[kind]:
                assert len(sha) == 64 and size > 0 and rel.endswith((".onnx", ".onnx_data")), rel
    rel, sha, size = mm._TOKENIZER
    assert rel == "tokenizer.json" and len(sha) == 64 and size > 0


def test_is_available_needs_no_torch():
    # Blocks torch/transformers imports outright — ONNX path must not touch them.
    saved = {k: sys.modules.get(k) for k in ("torch", "transformers")}
    try:
        sys.modules["torch"] = None
        sys.modules["transformers"] = None
        assert mm.is_available() is True
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


# ── NaFlex image preprocessing parity vs transformers ─────────────────────

def test_preprocessor_matches_transformers_naflex():
    try:
        from transformers import Siglip2ImageProcessor
    except Exception:
        print("skip preprocessor parity: transformers not installed")
        return
    import numpy as np
    from PIL import Image

    proc = Siglip2ImageProcessor(max_num_patches=576)
    images = [
        Image.new("RGB", (512, 512), (120, 60, 200)),
        Image.new("RGB", (300, 900), (10, 200, 30)),
        Image.effect_noise((1200, 200), 50).convert("RGB"),
    ]
    for img in images:
        ref = proc(images=[img], return_tensors="np")
        pv, mask, spatial = mm._preprocess_image(img)
        assert np.array_equal(ref["spatial_shapes"][0].astype(np.int64), spatial), img.size
        assert np.array_equal(ref["pixel_attention_mask"][0].astype(np.int64), mask), img.size
        diff = float(np.abs(ref["pixel_values"][0].astype(np.float32) - pv).max())
        assert diff < 1e-4, (img.size, diff)


# ── Embedding parity vs transformers (needs cached ONNX + weights) ────────

def test_embedding_parity_vs_transformers():
    if not mm.model_cached():
        print("skip embedding parity: SigLIP2 ONNX model not cached")
        return
    try:
        import numpy as np
        from PIL import Image
        from transformers import Siglip2Model, Siglip2Processor
    except Exception as exc:
        print(f"skip embedding parity: {exc}")
        return
    try:
        model = Siglip2Model.from_pretrained(mm.MODEL_ID)
    except Exception as exc:
        print(f"skip embedding parity: reference weights unavailable ({exc})")
        return
    proc = Siglip2Processor.from_pretrained(mm.MODEL_ID)
    texts = ["a red square", "a green triangle", "a blue circle"]
    images = [
        Image.new("RGB", (256, 256), (220, 20, 20)),
        Image.new("RGB", (256, 256), (20, 200, 20)),
        Image.new("RGB", (256, 256), (20, 20, 220)),
    ]
    with patch.dict(os.environ, {"SIGLIP2_LOCAL_FILES_ONLY": "1"}):
        t_onnx = np.array(mm.embed_text_multimodal(texts), dtype=np.float32)
        v_onnx = np.array(mm.embed_image(images), dtype=np.float32)
    ref_t = model.get_text_features(**proc(text=texts, padding="max_length", max_length=64, return_tensors="np"))
    v_inputs = proc(images=images, return_tensors="np")
    ref_v = model.get_image_features(**v_inputs)
    ref_t = np.asarray(ref_t) / np.linalg.norm(np.asarray(ref_t), axis=-1, keepdims=True)
    ref_v = np.asarray(ref_v) / np.linalg.norm(np.asarray(ref_v), axis=-1, keepdims=True)
    assert t_onnx.shape == (3, 768) and v_onnx.shape == (3, 768)
    assert np.allclose(np.linalg.norm(t_onnx, axis=-1), 1.0, atol=1e-4)
    assert np.allclose(np.linalg.norm(v_onnx, axis=-1), 1.0, atol=1e-4)
    cos_t = float(np.min(np.sum(t_onnx * ref_t, axis=-1)))
    cos_v = float(np.min(np.sum(v_onnx * ref_v, axis=-1)))
    assert cos_t >= 0.99, cos_t
    assert cos_v >= 0.99, cos_v
    # Top-1 cross-modal retrieval preserved.
    sims = t_onnx @ v_onnx.T
    assert list(np.argmax(sims, axis=1)) == [0, 1, 2], sims
    # Deterministic across calls.
    assert np.allclose(t_onnx, np.array(mm.embed_text_multimodal(texts), dtype=np.float32))


# ── Wiring checks (no lancedb / no model needed) ──────────────────────────

def test_scope_filters_match_granite_rule():
    from app.capabilities import retrieve_multimodal as rm
    cfg = types.SimpleNamespace(rag=types.SimpleNamespace(scope="user"))
    with patch("app.core.config_manager.get_config", return_value=cfg):
        assert rm._scope_filters("conv1") is None
    cfg.rag.scope = "conversation"
    with patch("app.core.config_manager.get_config", return_value=cfg):
        assert rm._scope_filters("conv1") == {"conversation_id": "conv1"}
        assert rm._scope_filters(None) is None


def test_search_vision_slices_top_k_and_maps_score():
    class FakeQ:
        def metric(self, *a, **k): return self
        def where(self, *a, **k): return self
        def limit(self, *a, **k): return self
        def to_list(self):
            return [{"chunk_id": f"c{i}", "media_path": f"/p/{i}.png", "_distance": i * 0.1}
                    for i in range(10)]

    class FakeTable:
        def search(self, q): return FakeQ()

    with patch.object(vs, "_LANCE_OK", True), patch.object(vs, "_get_table", return_value=FakeTable()):
        rows = vs.search_vision([0.0] * 768, user_id=1, top_k=5)
    assert len(rows) == 5
    assert [round(r["_score"], 6) for r in rows] == [round(1.0 - i * 0.1, 6) for i in range(5)]


def test_build_where_parity_with_granite():
    from app.rag.vector_store import _build_where as granite_where
    filters = {"user_id": 1, "conversation_id": "c1", "year": {"gte": 2020, "lt": 2025}}
    assert vs._build_where(filters) == granite_where(filters)


def test_describe_data_uris_ignores_non_compat_provider():
    from app.capabilities import vision

    class DummyProvider:
        pass

    cfg = types.SimpleNamespace(vision=types.SimpleNamespace(provider="gguf", model=""))
    with patch("app.core.config_manager.get_config", return_value=cfg), \
         patch("app.providers.factory.ProviderFactory.get_provider", return_value=DummyProvider()), \
         patch.object(vision, "_describe") as described:
        assert vision._compat_provider(cfg.vision) is None
        import asyncio
        assert asyncio.run(vision.describe_data_uris(["data:image/png;base64,AA"], "hi")) == ""
    described.assert_not_called()


# ── Prewarm + query guard ─────────────────────────────────────────────────

def test_prewarm_downloads_all_files_when_missing():
    seen = []
    with patch.object(mm, "_loaded", False), \
         patch.object(mm, "model_cached", return_value=False), \
         patch.object(mm, "_cache_dir", return_value=Path("/tmp/siglip2-prewarm-test")), \
         patch.object(mm, "_offline", return_value=False), \
         patch.object(mm, "_ensure_file", side_effect=lambda *args: seen.append(args)):
        assert mm.prewarm() is True
    assert len(seen) == 5  # tokenizer + text(.onnx,.onnx_data) + vision(.onnx,.onnx_data)
    assert {a[0] for a in seen} == {e[0] for e in mm._all_files()}


def test_prewarm_noop_when_cached_or_loaded():
    with patch.object(mm, "_loaded", False), patch.object(mm, "model_cached", return_value=True), \
         patch.object(mm, "_ensure_file") as ensure:
        assert mm.prewarm() is True
    ensure.assert_not_called()
    with patch.object(mm, "_loaded", True), patch.object(mm, "_ensure_file") as ensure:
        assert mm.prewarm() is True
    ensure.assert_not_called()


def test_siglip_retrieve_skips_when_model_not_cached():
    from app.capabilities import retrieve_multimodal as rm
    with patch.object(mm, "model_cached", return_value=False), \
         patch.object(mm, "embed_text_multimodal") as embed:
        out = rm._siglip_retrieve("what is this", 1, None)
    assert out == {"short_texts": [], "image_refs": []}
    embed.assert_not_called()


def test_processor_prewarm_respects_env_and_isolates_errors():
    from app.rag.processor import RAGProcessor
    calls = []

    def boom(_texts):
        calls.append("granite")
        raise RuntimeError("offline")

    targets = {
        "embed_text": boom,
        "rerank": lambda *a, **k: calls.append("rerank") or [],
        "_get_ocr_engine": lambda: calls.append("ocr") or object(),
        "prewarm": lambda: calls.append("siglip") or True,
    }
    with patch("app.rag.embedder.embed_text", targets["embed_text"]), \
         patch("app.rag.reranker.rerank", targets["rerank"]), \
         patch("app.services.file_processor._get_ocr_engine", targets["_get_ocr_engine"]), \
         patch("app.rag.embedder_multimodal.prewarm", targets["prewarm"]), \
         patch.object(RAGProcessor, "ensure_ready"):
        with patch.dict(os.environ, {"LMWEBUI_RAG_PREWARM": "0"}):
            RAGProcessor().prewarm()
        assert calls == []
        with patch.dict(os.environ, {"LMWEBUI_RAG_PREWARM": "1"}):
            RAGProcessor().prewarm()
    assert calls == ["granite", "rerank", "ocr", "siglip"]  # granite failed but the rest still ran


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print(f"ok {t.__name__}")
    print(f"{len(tests)} tests passed")
