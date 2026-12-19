"""Single-checkpoint txt2img models (SD 1.5, SDXL) — the only entries stored in
models/checkpoints rather than models/diffusion_models."""
MODELS = {
    "sdxl": {
        "name": "SDXL Base 1.0",
        "filename": "sd_xl_base_1.0.safetensors",
        "url": "https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/resolve/main/sd_xl_base_1.0.safetensors",
        "size": "~6.9 GB", "size_bytes": 6900000000,
        "default_width": 1024,
        "default_height": 1024,
        "default_steps": 25,
    },
    "sd15": {
        "name": "Stable Diffusion 1.5",
        "filename": "v1-5-pruned-emaonly.safetensors",
        "url": "https://huggingface.co/stable-diffusion-v1-5/stable-diffusion-v1-5/resolve/main/v1-5-pruned-emaonly.safetensors",
        "size": "~4 GB", "size_bytes": 4000000000,
        "default_width": 512,
        "default_height": 512,
        "default_steps": 25,
    },
}

ASSETS = {}


def build(params: dict) -> dict:
    """txt2img from a single checkpoint — the shape SD1.5 and SDXL share.

    `ckpt_name` arrives already resolved against the checkpoints ComfyUI reports, never
    assembled from the model key: `"sdxl" + ".safetensors"` was the bug that made every
    generation fail validation.
    """
    return {
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "seed": params.get("seed", 42),
                "steps": params["steps"],
                "cfg": params["cfg"],
                "sampler_name": "euler",
                "scheduler": "normal",
                "denoise": 1,
                "model": ["4", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["5", 0],
            },
        },
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": params["ckpt_name"]}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {"width": params["width"], "height": params["height"], "batch_size": 1}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": params["prompt"], "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": params.get("negative", ""), "clip": ["4", 1]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "lmwebui", "images": ["8", 0]}},
    }
