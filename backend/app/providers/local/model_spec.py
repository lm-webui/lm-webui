"""Declarative per-model spec for the local GGUF (llama-server) provider.

Model quirks live in config data (``gguf.models.<id>``), not in name-based branches.
Unset (``None``) fields inherit from global config / env / hardware defaults, so
legacy override dicts (``mmproj``, ``chat_template_file``, ``extra_args``, ...) keep
loading unchanged.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

SUPPORTED_ENGINES = {"llamacpp"}
BACKENDS = {"auto", "cuda", "rocm", "vulkan", "metal", "cpu", "system"}


class ModelSpec(BaseModel):
    """Effective launch + capability description for one GGUF model."""

    model_config = ConfigDict(extra="allow")  # forward-compatible with hand-written configs

    engine: str = Field(default="llamacpp", description="Inference engine (only llamacpp is wired)")
    backend: str = Field(default="auto", description="Declarative backend hint (auto|cuda|rocm|vulkan|metal|cpu|system)")
    binary_path: Optional[str] = Field(default=None, description="Per-model llama-server binary override (e.g. a fork)")
    capabilities: list[str] = Field(
        default_factory=lambda: ["chat", "tools"],
        description="chat | tools | vision | thinking | embeddings | rerank",
    )
    ctx_size: Optional[int] = Field(default=None, ge=1, description="llama-server --ctx-size (None = inherit global)")
    n_gpu_layers: Optional[int] = Field(default=None, description="llama-server --gpu-layers number (None = inherit)")
    flash_attn: Optional[Literal["auto", "on", "off"]] = Field(default=None, description="llama-server --flash-attn")
    cache_type_k: Optional[str] = Field(default=None, description="KV cache type for K (None = inherit)")
    cache_type_v: Optional[str] = Field(default=None, description="KV cache type for V (None = inherit)")
    parallel: Optional[int] = Field(default=None, ge=1, description="llama-server --parallel slots")
    jinja: Optional[bool] = Field(default=None, description="Enable --jinja")
    chat_template_file: Optional[str] = Field(default=None, description="llama-server --chat-template-file (relative paths resolve against the model bundle dir)")
    chat_template_kwargs: Optional[dict[str, Any]] = Field(default=None, description="--chat-template-kwargs JSON")
    mmproj: Optional[str] = Field(default=None, description="Vision projector GGUF (auto-detected from bundle if omitted)")
    # Per-model card defaults (win over request fields; per-request metadata["gguf"] still wins).
    temperature: Optional[float] = Field(default=None, description="Model-card recommended temperature")
    top_p: Optional[float] = Field(default=None, description="Model-card recommended top_p")
    top_k: Optional[int] = Field(default=None, description="Model-card recommended top_k (0 = disabled)")
    min_p: Optional[float] = Field(default=None, description="Model-card recommended min_p")
    repeat_penalty: Optional[float] = Field(default=None, description="Model-card recommended repeat_penalty")
    reasoning_effort: Optional[str] = Field(default=None, description="--reasoning-effort LEVEL (low|medium|high)")
    reasoning_budget: Optional[int] = Field(default=None, description="--reasoning-budget N tokens (-1 = unlimited)")
    draft_model: Optional[str] = Field(default=None, description="Speculative draft GGUF (--spec-draft-model; relative to bundle dir)")
    spec_type: Optional[str] = Field(default=None, description="--spec-type, e.g. draft-dflash2 | draft-dspark | draft-mtp")
    extra_args: list[str] = Field(default_factory=list, description="Extra llama-server CLI args for this model")
