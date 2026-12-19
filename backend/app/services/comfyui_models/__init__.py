"""Image-model catalog: one module per model family, merged into a single registry.

`comfyui_runtime` re-exports everything here; routes and local_image import from there.
The engine directory (`comfyui_runtime.models_dir`) is imported lazily to avoid a cycle.
"""
from pathlib import Path
from typing import Dict, List, Optional

from . import flux2, hunyuan, krea2, minimax, moss, qwen, sd
from .common import SUBDIRS

# Models with a `family` live in models/diffusion_models; the rest (sd) in models/checkpoints.
FAMILIES = {"qwen": qwen, "krea2": krea2, "flux2": flux2, "hunyuan": hunyuan, "minimax": minimax, "moss": moss}

MODEL_CATALOG: Dict[str, Dict] = {**sd.MODELS, **qwen.MODELS, **krea2.MODELS,
                                  **flux2.MODELS, **hunyuan.MODELS, **minimax.MODELS, **moss.MODELS}
MODEL_ASSETS: Dict[str, Dict] = {**sd.ASSETS, **qwen.ASSETS, **krea2.ASSETS,
                                 **flux2.ASSETS, **hunyuan.ASSETS, **minimax.ASSETS, **moss.ASSETS}

# Two families writing the same filename into models/text_encoders or models/vae would
# silently shadow each other on disk.
_seen = [(a["kind"], a["filename"]) for a in MODEL_ASSETS.values()]
assert len(_seen) == len(set(_seen)), f"duplicate asset filename: {_seen}"
for _key, _entry in MODEL_CATALOG.items():
    assert all(aid in MODEL_ASSETS for aid in _entry.get("assets", [])), _key


def _models_dir(kind: str) -> Path:
    from app.services.comfyui_runtime import models_dir
    return models_dir(kind)


def _engine_dir() -> Path:
    from app.services.comfyui_runtime import engine_dir
    return engine_dir()


def asset_entries() -> List[Dict]:
    # Only the companions (text encoders, VAE). The diffusion model itself is a catalog
    # preset and is downloaded by model_id; listing it here too showed it twice in Runtime Manager.
    return [{"id": key, **value} for key, value in MODEL_ASSETS.items()]


def model_missing(model: str) -> List[str]:
    entry = MODEL_CATALOG.get((model or "").strip().lower())
    if not entry or not entry.get("family"):
        return []
    paths = [_models_dir("diffusion") / entry["filename"]]
    paths += [_models_dir(MODEL_ASSETS[aid]["kind"]) / MODEL_ASSETS[aid]["filename"]
              for aid in entry.get("assets", [])]
    base = _engine_dir()
    return [str(path.relative_to(base)) for path in paths if not path.is_file()]


def available_models() -> List[str]:
    """Model values the image generator can resolve right now."""
    from app.services.comfyui_runtime import comfyui_runtime
    models = set(comfyui_runtime.checkpoints())
    models.update(key for key, entry in MODEL_CATALOG.items()
                 if entry.get("family") and not model_missing(key))
    return sorted(models)


def catalog_entries() -> List[Dict]:
    """Catalog in the shape the presets route/UI expect."""
    return [{"id": key, **meta} for key, meta in MODEL_CATALOG.items()]


def checkpoint_for(model: str) -> Optional[str]:
    """The filename a model key requires, or None if the key is unknown."""
    entry = MODEL_CATALOG.get((model or "").strip().lower())
    return entry["filename"] if entry else None


def build_workflow(model: str, params: dict) -> dict:
    """Fill filename params from the catalog and dispatch to the family's graph builder."""
    key = (model or "").strip().lower()
    entry = MODEL_CATALOG.get(key) or {}
    p = dict(params)
    p["model"] = key
    p["model_filename"] = entry.get("filename") or p.get("model_filename", "")
    p.setdefault("ckpt_name", entry.get("filename"))
    for aid in entry.get("assets", []):
        asset = MODEL_ASSETS[aid]
        p[asset["slot"]] = asset["filename"]
    module = FAMILIES.get(entry.get("family"), sd)
    return module.build(p)
