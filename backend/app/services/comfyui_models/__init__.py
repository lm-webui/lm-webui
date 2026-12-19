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


def _file_path(kind: str, filename: str) -> Path:
    if kind == "checkpoint":
        from app.services.comfyui_runtime import checkpoints_dir
        return checkpoints_dir() / filename
    return _models_dir(kind) / filename


def model_files(model: str) -> List[Dict]:
    """Every file a model needs, in download order, with its ComfyUI target folder.

    Diffusion model first, then its companion assets (text encoder(s), VAE) — each family
    module's `assets` list. sd models are a single checkpoint.
    """
    entry = MODEL_CATALOG.get((model or "").strip().lower())
    if not entry:
        return []
    out: List[Dict] = []

    def add(kind: str, name: str, meta: Dict) -> None:
        path = _file_path(kind, meta["filename"])
        out.append({
            "kind": kind, "name": name, "filename": meta["filename"], "url": meta["url"],
            "size": meta["size"], "size_bytes": meta.get("size_bytes", 0),
            "target_dir": str(path.parent), "installed": path.is_file(),
        })

    if entry.get("family"):
        add("diffusion", entry["name"], entry)
        for aid in entry.get("assets", []):
            asset = MODEL_ASSETS[aid]
            add(asset["kind"], asset["name"], asset)
    else:
        add("checkpoint", entry["name"], entry)
    return out


def model_missing(model: str) -> List[str]:
    if not MODEL_CATALOG.get((model or "").strip().lower()):
        return []
    base = _engine_dir()
    return [str((Path(f["target_dir"]) / f["filename"]).relative_to(base))
            for f in model_files(model) if not f["installed"]]


def available_models() -> List[str]:
    """Model values the image generator can resolve right now."""
    from app.services.comfyui_runtime import comfyui_runtime
    models = set(comfyui_runtime.checkpoints())
    models.update(key for key in MODEL_CATALOG if not model_missing(key))
    return sorted(models)


def catalog_entries() -> List[Dict]:
    """Catalog in the shape the presets route/UI expect."""
    return [{"id": key, **meta} for key, meta in MODEL_CATALOG.items()]


def _remaining_bytes(f: Dict) -> int:
    """Bytes still to fetch for one file: 0 when installed, size minus the `.part` already
    on disk (resumable) otherwise."""
    target = Path(f["target_dir"]) / f["filename"]
    if target.is_file():
        return 0
    part = Path(f["target_dir"]) / f"{f['filename']}.part"
    done = part.stat().st_size if part.is_file() else 0
    return max(f["size_bytes"] - done, 0)


def bundle_entries() -> List[Dict]:
    """One card per model for the UI: all its files, total size, and how much is left."""
    out = []
    for key, entry in MODEL_CATALOG.items():
        files = model_files(key)
        total = sum(f["size_bytes"] for f in files)
        remaining = sum(_remaining_bytes(f) for f in files)
        out.append({
            "id": key, "name": entry["name"], "family": entry.get("family"),
            "size_bytes": total, "missing_bytes": remaining, "installed": remaining == 0,
            "files": [{k: v for k, v in f.items() if k != "target_dir"} for f in files],
        })
    return out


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
