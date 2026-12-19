"""MiniMax H3 Image (Comfy-Org/MiniMax-H3-Image).

Graph mirrors Comfy-Org/workflow_templates image_minimax_h3_image_t2i, minus the optional
TextGenerateV2 prompt-enhancer branch. Needs ComfyUI >= v0.45 (nodes_minimax_h3.py).
"""
_REPO = "https://huggingface.co/Comfy-Org/MiniMax-H3-Image/resolve/main"

MODELS = {
    "minimax-h3-image": {
        "name": "MiniMax H3 Image (INT8)", "family": "minimax",
        "filename": "minimax_h3_image_pruned_int8_convrot.safetensors", "size": "~20.98 GB", "size_bytes": 20980000000,
        "url": f"{_REPO}/diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors",
        "default_width": 1024, "default_height": 1024, "default_steps": 6, "default_cfg": 1.0,
        "default_scheduler": "simple",
        "assets": ["minimax-text-encoder", "minimax-vae"],
    },
}

ASSETS = {
    "minimax-text-encoder": {
        "name": "MiniMax H3 Image text encoder", "filename": "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
        "url": f"{_REPO}/text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
        "kind": "text_encoder", "slot": "text_encoder", "size": "~27.14 GB", "size_bytes": 27140000000,
    },
    "minimax-vae": {
        "name": "MiniMax H3 Image VAE", "filename": "minimax_h3_image_vae_fp16.safetensors",
        "url": f"{_REPO}/vae/minimax_h3_image_vae_fp16.safetensors",
        "kind": "vae", "slot": "vae", "size": "~1.17 GB", "size_bytes": 1170000000,
    },
}


def build(params: dict) -> dict:
    """Both the positive conditioning and the latent come out of MiniMaxH3ImageConditioning
    (outputs 0 and 1); the negative is that conditioning zeroed out."""
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": params["model_filename"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": params["text_encoder"], "type": "minimax"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": params["vae"]}},
        "4": {"class_type": "MiniMaxH3ImageConditioning", "inputs": {
            "clip": ["2", 0], "vae": ["3", 0], "prompt": params["prompt"],
            "width": params["width"], "height": params["height"]}},
        "5": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "KSampler", "inputs": {
            "seed": params["seed"], "steps": params["steps"], "cfg": params["cfg"],
            "sampler_name": "euler", "scheduler": params.get("scheduler", "normal"), "denoise": 1,
            "model": ["1", 0], "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["4", 1]}},
        "7": {"class_type": "VAEDecode", "inputs": {"samples": ["6", 0], "vae": ["3", 0]}},
        "8": {"class_type": "SaveImage", "inputs": {"filename_prefix": "lmwebui-minimax", "images": ["7", 0]}},
    }
