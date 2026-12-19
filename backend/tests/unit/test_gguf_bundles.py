"""GGUF bundle resolution: companion mmproj selection, capabilities, unified scanner.

Run: python backend/tests/unit/test_gguf_bundles.py  (no pytest required)
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.services.gguf_manager import bundle_id, quant_token, scan_bundles  # noqa: E402
from app.services import gguf_manager  # noqa: E402
from app.services.gguf_resolver import GGUFResolver  # noqa: E402


def _f(name, size=100):
    return {"filename": name, "url": f"https://hf/{name}", "size": size,
            "quant": quant_token(name), "kind": "mmproj" if "mmproj" in name.lower() else "model"}


def _bundle(main_name, mmproj_names):
    r = GGUFResolver()
    return r._build_bundle(_f(main_name), [_f(m) for m in mmproj_names], bundle_id(main_name))


def test_quant_token_and_bundle_id():
    assert quant_token("gemma-3-4b-it-Q4_K_M.gguf") == "Q4_K_M"
    assert quant_token("mmproj-model-f16.gguf") == "F16"
    assert quant_token("mmproj-BF16.gguf") == "BF16"
    assert quant_token("plain-model.gguf") is None
    assert bundle_id("nemotron-3.5-bolt-e4b-Q4_K_M.gguf") == "nemotron-3.5-bolt-e4b"
    assert bundle_id("mmproj-model-f16.gguf") == "mmproj-model"


def test_mmproj_prefers_same_quant():
    b = _bundle("m-Q4_K_M.gguf", ["mmproj-model-f16.gguf", "mmproj-model-Q4_K_M.gguf"])
    assert b["mmproj"]["filename"] == "mmproj-model-Q4_K_M.gguf"
    assert b["capabilities"] == ["text", "vision"]


def test_mmproj_falls_back_to_bf16_only_repo():
    b = _bundle("m-Q4_K_M.gguf", ["mmproj-model-bf16.gguf"])
    assert b["mmproj"]["filename"] == "mmproj-model-bf16.gguf"  # never renamed
    assert b["capabilities"] == ["text", "vision"]
    assert b["total_bytes"] == 200


def test_mmproj_ladder_prefers_q8_then_f16():
    assert _bundle("m-Q4_K_M.gguf", ["mmproj-f16.gguf", "mmproj-q8_0.gguf"])["mmproj"]["filename"] == "mmproj-q8_0.gguf"
    assert _bundle("m-Q4_K_M.gguf", ["mmproj-bf16.gguf", "mmproj-f16.gguf"])["mmproj"]["filename"] == "mmproj-f16.gguf"


def test_mmproj_ambiguous_when_nonstandard_quants():
    b = _bundle("m-Q4_K_M.gguf", ["mmproj-model-a.gguf", "mmproj-model-b.gguf"])
    assert b["mmproj"] is None
    assert b["mmproj_ambiguous"] is True
    assert b["capabilities"] == ["text"]
    assert len(b["mmproj_options"]) == 2


def test_text_only_model_gets_text_capability():
    b = _bundle("m-Q4_K_M.gguf", [])
    assert b["capabilities"] == ["text"]
    assert b["mmproj"] is None and b["mmproj_ambiguous"] is False


def test_scan_bundles_all_layouts():
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        old = gguf_manager.MODELS_DIR
        try:
            gguf = base / "gguf"
            # legacy flat text file
            gguf.mkdir(parents=True)
            (gguf / "old-Q4_0.gguf").write_bytes(b"x")
            # new multimodal bundle folder
            bdir = gguf / "new-model"
            bdir.mkdir()
            (bdir / "new-model-Q4_K_M.gguf").write_bytes(b"x")
            (bdir / "mmproj-model-bf16.gguf").write_bytes(b"y")
            # legacy vision bundle
            vdir = base / "vision" / "legacy-vis"
            vdir.mkdir(parents=True)
            (vdir / "vis-Q4_K_M.gguf").write_bytes(b"x")
            (vdir / "mmproj.gguf").write_bytes(b"y")

            gguf_manager.MODELS_DIR = gguf
            bundles = {b["id"]: b for b in scan_bundles()}
            assert bundles["old-Q4_0.gguf"]["capabilities"] == ["text"]
            assert bundles["new-model"]["capabilities"] == ["text", "vision"]
            assert bundles["new-model"]["mmproj"].endswith("mmproj-model-bf16.gguf")
            assert bundles["legacy-vis"]["capabilities"] == ["text", "vision"]
        finally:
            gguf_manager.MODELS_DIR = old


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("gguf-bundle-tests-ok")
