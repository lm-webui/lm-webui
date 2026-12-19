"""MOSS Image (Comfy-Org/MOSS-Image).

Graph mirrors Comfy-Org/workflow_templates image_moss_image_t2i, minus the optional
TextGenerateV2 prompt-enhancer and SkipLayerGuidanceDiTSimple (off by default) branches.
"""
from .common import unet_graph

_REPO = "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main"

MODELS = {
    "moss-image": {
        "name": "MOSS Image (SFT INT8)", "family": "moss",
        "filename": "moss_image_sft_int8_convrot.safetensors", "size": "~5.41 GB", "size_bytes": 5410000000,
        "url": f"{_REPO}/diffusion_models/moss_image_sft_int8_convrot.safetensors",
        "default_width": 1024, "default_height": 1024, "default_steps": 25, "default_cfg": 2.5,
        "default_scheduler": "simple",
        "assets": ["moss-text-encoder", "moss-vae"],
    },
}

ASSETS = {
    "moss-text-encoder": {
        "name": "MOSS Image text encoder", "filename": "qwen3.5_9b_int8_convrot.safetensors",
        "url": f"{_REPO}/text_encoders/qwen3.5_9b_int8_convrot.safetensors",
        "kind": "text_encoder", "slot": "text_encoder", "size": "~9.75 GB", "size_bytes": 9750000000,
    },
    "moss-vae": {
        "name": "MOSS Image VAE", "filename": "flux2-vae_small.safetensors",
        "url": f"{_REPO}/vae/flux2-vae_small.safetensors",
        "kind": "vae", "slot": "vae", "size": "~0.25 GB", "size_bytes": 250000000,
    },
}


def build(params: dict) -> dict:
    clip = {"class_type": "CLIPLoader", "inputs": {"clip_name": params["text_encoder"], "type": "moss_image"}}
    return unet_graph(params, clip, "EmptyFlux2LatentImage",
                      prefix="lmwebui-moss", sampler_name="er_sde")
