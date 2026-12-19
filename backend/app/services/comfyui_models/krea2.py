"""Krea 2 Turbo (Comfy-Org/Krea-2)."""
from .common import unet_graph

_REPO = "https://huggingface.co/Comfy-Org/Krea-2/resolve/main"

MODELS = {
    "krea-2-turbo": {
        "name": "Krea 2 Turbo (FP8)", "family": "krea2",
        "filename": "krea2_turbo_fp8_scaled.safetensors", "size": "~13.14 GB", "size_bytes": 13140000000,
        "url": f"{_REPO}/diffusion_models/krea2_turbo_fp8_scaled.safetensors",
        "default_width": 1024, "default_height": 1024, "default_steps": 8, "default_cfg": 1.0,
        "default_scheduler": "simple",
        "assets": ["krea2-text-encoder", "krea2-vae"],
    },
}

ASSETS = {
    "krea2-text-encoder": {
        "name": "Krea 2 text encoder", "filename": "qwen3vl_4b_fp8_scaled.safetensors",
        "url": f"{_REPO}/text_encoders/qwen3vl_4b_fp8_scaled.safetensors",
        "kind": "text_encoder", "slot": "text_encoder", "size": "~5.24 GB", "size_bytes": 5240000000,
    },
    "krea2-vae": {
        "name": "Krea 2 VAE", "filename": "qwen_image_vae.safetensors",
        "url": f"{_REPO}/vae/qwen_image_vae.safetensors",
        "kind": "vae", "slot": "vae", "size": "~0.25 GB", "size_bytes": 250000000,
    },
}


def build(params: dict) -> dict:
    clip = {"class_type": "CLIPLoader", "inputs": {"clip_name": params["text_encoder"], "type": "krea2"}}
    return unet_graph(params, clip, "EmptyLatentImage", prefix="lmwebui-krea2")
