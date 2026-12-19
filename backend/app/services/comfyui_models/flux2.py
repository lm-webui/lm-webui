"""Flux 2 Klein 4B (Comfy-Org/Flux-2-Klein-4B).

4B, not 9B: the 9B diffusion weights live in a gated BFL repo (anonymous download 401)
and Comfy-Org/Flux-2-Klein-9B only ships the text encoder + VAE.
"""
_REPO = "https://huggingface.co/Comfy-Org/Flux-2-Klein-4B/resolve/main"

MODELS = {
    "flux-2-klein-4b": {
        "name": "Flux 2 Klein 4B", "family": "flux2",
        "filename": "flux-2-klein-4b.safetensors", "size": "~7.75 GB", "size_bytes": 7750000000,
        "url": f"{_REPO}/split_files/diffusion_models/flux-2-klein-4b.safetensors",
        "default_width": 1024, "default_height": 1024, "default_steps": 4, "default_cfg": 1.0,
        "default_scheduler": "simple",
        "assets": ["flux2-text-encoder", "flux2-vae"],
    },
}

ASSETS = {
    "flux2-text-encoder": {
        "name": "Flux 2 Klein text encoder", "filename": "qwen_3_4b.safetensors",
        "url": f"{_REPO}/split_files/text_encoders/qwen_3_4b.safetensors",
        "kind": "text_encoder", "slot": "text_encoder", "size": "~8.04 GB", "size_bytes": 8040000000,
    },
    "flux2-vae": {
        "name": "Flux 2 Klein VAE", "filename": "flux2-vae.safetensors",
        "url": f"{_REPO}/split_files/vae/flux2-vae.safetensors",
        "kind": "vae", "slot": "vae", "size": "~336 MB", "size_bytes": 336000000,
    },
}


def build(params: dict) -> dict:
    """Distilled template: no plain KSampler — Flux2Scheduler drives a SamplerCustomAdvanced
    with a CFGGuider fed by zeroed-out conditioning as the negative."""
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": params["model_filename"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": params["text_encoder"], "type": "flux2"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": params["vae"]}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": params["prompt"], "clip": ["2", 0]}},
        "5": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "CFGGuider", "inputs": {
            "model": ["1", 0], "positive": ["4", 0], "negative": ["5", 0], "cfg": params["cfg"]}},
        "7": {"class_type": "RandomNoise", "inputs": {"noise_seed": params["seed"]}},
        "8": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "9": {"class_type": "Flux2Scheduler", "inputs": {
            "steps": params["steps"], "width": params["width"], "height": params["height"]}},
        "10": {"class_type": "EmptyFlux2LatentImage", "inputs": {
            "width": params["width"], "height": params["height"], "batch_size": 1}},
        "11": {"class_type": "SamplerCustomAdvanced", "inputs": {
            "noise": ["7", 0], "guider": ["6", 0], "sampler": ["8", 0],
            "sigmas": ["9", 0], "latent_image": ["10", 0]}},
        "12": {"class_type": "VAEDecode", "inputs": {"samples": ["11", 0], "vae": ["3", 0]}},
        "13": {"class_type": "SaveImage", "inputs": {"filename_prefix": "lmwebui-flux2", "images": ["12", 0]}},
    }
