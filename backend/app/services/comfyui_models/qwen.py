"""Qwen Image 2.1 Turbo (Comfy-Org/Qwen-Image-2.1)."""
from .common import unet_graph

_REPO = "https://huggingface.co/Comfy-Org/Qwen-Image-2.1/resolve/main"

MODELS = {
    "qwen-image-2.1-turbo": {
        "name": "Qwen Image 2.1 Turbo (INT8)", "family": "qwen",
        "filename": "qwen_image_2.1_turbo_int8_convrot.safetensors", "size": "~7.26 GB", "size_bytes": 7260000000,
        "url": f"{_REPO}/diffusion_models/qwen_image_2.1_turbo_int8_convrot.safetensors",
        "default_width": 1024, "default_height": 1024, "default_steps": 8, "default_cfg": 1.0,
        "default_scheduler": "simple",
        "assets": ["qwen-image-text-encoder", "qwen-image-vae"],
    },
}

ASSETS = {
    "qwen-image-text-encoder": {
        "name": "Qwen Image 2.1 Turbo text encoder", "filename": "qwen3vl_8b_int8_convrot.safetensors",
        "url": f"{_REPO}/text_encoders/qwen3vl_8b_int8_convrot.safetensors",
        "kind": "text_encoder", "slot": "text_encoder", "size": "~9.35 GB", "size_bytes": 9350000000,
    },
    "qwen-image-vae": {
        "name": "Qwen Image 2.1 Turbo VAE", "filename": "qwen_image_2.1_vae_bf16.safetensors",
        "url": f"{_REPO}/vae/qwen_image_2.1_vae_bf16.safetensors",
        "kind": "vae", "slot": "vae", "size": "~676 MB", "size_bytes": 676000000,
    },
}


def build(params: dict) -> dict:
    clip = {"class_type": "CLIPLoader", "inputs": {"clip_name": params["text_encoder"], "type": "qwen_image"}}
    return unet_graph(params, clip, "EmptySD3LatentImage", prefix="lmwebui-qwen")
