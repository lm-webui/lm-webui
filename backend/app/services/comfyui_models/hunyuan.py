"""Hunyuan Image 2.1 Distilled (Comfy-Org/Hunyuan-Image-2.1)."""
from .common import unet_graph

_REPO = "https://huggingface.co/Comfy-Org/Hunyuan-Image-2.1/resolve/main/split_files"

MODELS = {
    "hunyuan-image-2.1": {
        "name": "Hunyuan Image 2.1 (Distilled FP8)", "family": "hunyuan",
        "filename": "hunyuanimage2.1_distilled_fp8_e4m3fn.safetensors", "size": "~17.45 GB", "size_bytes": 17450000000,
        "url": f"{_REPO}/diffusion_models/hunyuanimage2.1_distilled_fp8_e4m3fn.safetensors",
        "default_width": 1024, "default_height": 1024, "default_steps": 8, "default_cfg": 1.0,
        "default_scheduler": "simple",
        "assets": ["hunyuan-text-encoder", "hunyuan-glyph-encoder", "hunyuan-vae"],
    },
}

ASSETS = {
    "hunyuan-text-encoder": {
        "name": "Hunyuan Image 2.1 text encoder (Qwen 2.5 VL)", "filename": "qwen_2.5_vl_7b_fp8_scaled.safetensors",
        "url": f"{_REPO}/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors",
        "kind": "text_encoder", "slot": "text_encoder", "size": "~9.38 GB", "size_bytes": 9380000000,
    },
    "hunyuan-glyph-encoder": {
        "name": "Hunyuan Image 2.1 glyph encoder (ByT5)", "filename": "byt5_small_glyphxl_fp16.safetensors",
        "url": f"{_REPO}/text_encoders/byt5_small_glyphxl_fp16.safetensors",
        "kind": "text_encoder", "slot": "text_encoder2", "size": "~0.44 GB", "size_bytes": 440000000,
    },
    "hunyuan-vae": {
        "name": "Hunyuan Image 2.1 VAE", "filename": "hunyuan_image_2.1_vae_fp16.safetensors",
        "url": f"{_REPO}/vae/hunyuan_image_2.1_vae_fp16.safetensors",
        "kind": "vae", "slot": "vae", "size": "~0.81 GB", "size_bytes": 810000000,
    },
}


def build(params: dict) -> dict:
    clip = {"class_type": "DualCLIPLoader", "inputs": {
        "clip_name1": params["text_encoder"], "clip_name2": params["text_encoder2"],
        "type": "hunyuan_image"}}
    return unet_graph(params, clip, "EmptyHunyuanImageLatent", prefix="lmwebui-hunyuan")
