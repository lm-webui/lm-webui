"""Shared shapes for the model-family modules in this package.

Each family module exposes `MODELS`, `ASSETS` and `build(params)`:

- `MODELS[key]`: catalog entry (name, family, filename, url, size, defaults, assets)
- `ASSETS[id]`: companion file (name, filename, url, kind, slot, size)
- `build(params)`: the ComfyUI /prompt graph for that family

`params` is filled by `build_workflow()` from MODELS/ASSETS, so graphs never hardcode
filenames: `model_filename`, `ckpt_name`, `text_encoder`, `text_encoder2`, `vae`, plus
`prompt, negative, width, height, steps, cfg, scheduler, seed`.
"""

# Asset `kind` -> folder under <engine>/models
SUBDIRS = {
    "diffusion": "diffusion_models",
    "text_encoder": "text_encoders",
    "vae": "vae",
}


def unet_graph(params: dict, clip_loader: dict, latent_class: str,
               prefix: str = "lmwebui", sampler_name: str = "euler") -> dict:
    """UNET silhouette shared by Qwen / Krea 2 / Hunyuan / MOSS: diffusion UNet + text
    encoder(s) + VAE loaded from ComfyUI's own model folders, KSampler."""
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": params["model_filename"], "weight_dtype": "default"}},
        "2": clip_loader,
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": params["vae"]}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": params["prompt"], "clip": ["2", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": params.get("negative", ""), "clip": ["2", 0]}},
        "6": {"class_type": latent_class, "inputs": {"width": params["width"], "height": params["height"], "batch_size": 1}},
        "7": {"class_type": "KSampler", "inputs": {
            "seed": params["seed"], "steps": params["steps"], "cfg": params["cfg"],
            "sampler_name": sampler_name, "scheduler": params.get("scheduler", "normal"), "denoise": 1,
            "model": ["1", 0], "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["6", 0]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": prefix, "images": ["8", 0]}},
    }
