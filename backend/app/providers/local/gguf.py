"""
GGUF Provider Implementation
Runs local GGUF models in a managed ``llama-server`` subprocess (llama.cpp binary)
bound to 127.0.0.1 and talks to it over the OpenAI-compatible HTTP API.

Replaces the in-process ``llama-cpp-python`` path (kept only by the legacy
installer rebuild script, deprecated): architecture support now tracks the
llama-server binary instead of a rebuildable Python wheel.
"""
import json
import logging
import os
from pathlib import Path
from typing import List, Dict, Optional, Any, AsyncGenerator

from ..base import BaseProvider
from ..schemas import ModelMetadata, GenerateRequest, GenerateResponse, ModelEvent
from app.core.error_handlers import ModelNotFoundError, ProviderError
from app.runtime.lifecycle import lifecycle_for
from .llama_server import (
    LlamaServerManager,
    build_chat_payload,
    build_server_args,
    classify_llama_error,
    parse_sse_line,
)
from .model_spec import ModelSpec, SUPPORTED_ENGINES

logger = logging.getLogger(__name__)

# Hardware-aware defaults — computed once at import time
try:
    from app.hardware.detection import get_llamacpp_settings
    _HW_SETTINGS = get_llamacpp_settings()
except Exception:
    _HW_SETTINGS = {}


def _get_models_base() -> str:
    from app.core.config_manager import get_models_dir
    return str(get_models_dir())


def _find_bundle_for_path(model_path: str) -> Optional[Dict[str, Any]]:
    try:
        from app.services.gguf_manager import scan_bundles
        for b in scan_bundles():
            if os.path.abspath(b["main"]) == os.path.abspath(model_path):
                return b
    except Exception:
        pass
    return None


def _forbidden_ports() -> set[int]:
    """Ports the text llama-server must never pick: FastAPI backend + vision server."""
    ports: set[int] = set()
    for env_key, default in (("APP_SERVER_PORT", 7070), ("VISION_PORT", 8081)):
        try:
            val = int(os.environ.get(env_key, "") or default)
            if val:
                ports.add(val)
        except ValueError:
            pass
    try:
        from app.core.config_manager import get_config
        vision_port = int(getattr(get_config().vision, "port", 0) or 0)
        if vision_port:
            ports.add(vision_port)
    except Exception:
        pass
    return ports


def _error_message(exc: BaseException) -> str:
    """Extract the human message from a ProviderError's ErrorResponse envelope."""
    detail = getattr(exc, "detail", None)
    if isinstance(detail, dict):
        err = detail.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
    return str(exc)


def _resolve_aux_path(value: Optional[str], model_path: str) -> Optional[str]:
    """Resolve a ModelSpec side-file (template, mmproj, draft) relative to the model's bundle dir."""
    if not value:
        return value
    p = Path(value)
    if p.is_absolute():
        return str(p)
    return str((Path(model_path).parent / p).resolve())


_SAMPLING_FIELDS = ("temperature", "top_p", "top_k", "min_p", "repeat_penalty")
_SPEC_FIELDS = (
    "ctx_size", "n_gpu_layers", "flash_attn", "cache_type_k", "cache_type_v",
    "parallel", "jinja", "chat_template_file", "chat_template_kwargs", "mmproj",
    "reasoning_effort", "reasoning_budget", "draft_model", "spec_type",
) + _SAMPLING_FIELDS


class GGUFProvider(BaseProvider):
    """Provider for local GGUF models (managed llama-server subprocess)."""

    def __init__(self):
        super().__init__("gguf", "Local GGUF")
        self._models_dir = _get_models_base()
        self._user_config: Dict[str, Any] = {}  # UI-driven overrides
        self._manager = LlamaServerManager(name="gguf", forbidden_ports=_forbidden_ports())

    def _gguf_cfg(self):
        try:
            from app.core.config_manager import get_config
            return get_config().gguf
        except Exception:
            return None

    def get_config(self) -> Dict[str, Any]:
        """Return the effective config (env defaults + user overrides + active model)."""
        gguf_cfg = self._gguf_cfg()
        return {
            "n_ctx": self._resolve_param("GGUF_N_CTX", 8192, int),
            "n_gpu_layers": self._resolve_param("GGUF_N_GPU_LAYERS", _HW_SETTINGS.get("n_gpu_layers", -1), int),
            "flash_attn": self._resolve_param_bool("GGUF_FLASH_ATTN", _HW_SETTINGS.get("flash_attn", True)),
            "cache_type_k": self._resolve_param_str("GGUF_CACHE_TYPE_K", "q8_0"),
            "cache_type_v": self._resolve_param_str("GGUF_CACHE_TYPE_V", "q8_0"),
            "n_threads": self._resolve_param("GGUF_N_THREADS", _HW_SETTINGS.get("n_threads", 0), int),
            "use_mmap": self._resolve_param_bool("GGUF_USE_MMAP", _HW_SETTINGS.get("use_mmap", True)),
            "use_mlock": self._resolve_param_bool("GGUF_USE_MLOCK", _HW_SETTINGS.get("use_mlock", False)),
            "parallel": self._resolve_param("GGUF_PARALLEL", getattr(gguf_cfg, "parallel", 1), int),
            "jinja": self._resolve_param_bool("GGUF_JINJA", getattr(gguf_cfg, "jinja", True)),
            "server_port": self._manager.port,
            "model_loaded": self._manager.running,
            "model_path": self._manager.model_path or None,
        }

    def update_config(self, overrides: Dict[str, Any]) -> Dict[str, Any]:
        """Apply user-configurable overrides. Only accepts safe keys."""
        allowed = {"n_ctx", "n_gpu_layers", "cache_type_k", "cache_type_v", "parallel", "jinja"}
        for key, value in overrides.items():
            if key in allowed:
                self._user_config[key] = value
        # Unload so the next load picks up new config
        if self._manager.running:
            self.unload_model()
        return self.get_config()

    def _resolve_param(self, key: str, default: Any, cast: type) -> Any:
        """Resolve a param: user_config > env > default."""
        param = key.removeprefix("GGUF_").lower()
        if param in self._user_config:
            try:
                return cast(self._user_config[param])
            except (ValueError, TypeError):
                return default
        try:
            val = os.environ.get(key)
            return cast(val) if val is not None else default
        except (ValueError, TypeError):
            return default

    def _resolve_param_bool(self, key: str, default: bool) -> bool:
        param = key.removeprefix("GGUF_").lower()
        if param in self._user_config:
            val = self._user_config[param]
            if isinstance(val, bool):
                return val
            return str(val).lower() in ("1", "true", "yes")
        val = os.environ.get(key)
        if val is None:
            return default
        return val.lower() in ("1", "true", "yes")

    def _resolve_param_str(self, key: str, default: str) -> str:
        param = key.removeprefix("GGUF_").lower()
        if param in self._user_config:
            return str(self._user_config[param])
        return os.environ.get(key, default)

    async def list_models(self, api_key: Optional[str] = None) -> List[ModelMetadata]:
        """List installed GGUF bundles (text + multimodal) from the unified scanner."""
        from app.services.gguf_manager import scan_bundles
        models = []
        for b in scan_bundles():
            models.append(ModelMetadata(
                id=b["name"],
                name=b["name"],
                provider="gguf",
                path=b["main"],
                type="chat"
            ))
        return models

    # ── Adjustable parameters ──────────────────────────────────────────
    # GGUF_N_CTX / GGUF_N_GPU_LAYERS / GGUF_FLASH_ATTN / GGUF_CACHE_TYPE_K/V
    # GGUF_PARALLEL / GGUF_JINJA / GGUF_SERVER_PORT (0 = ephemeral)
    # LLAMA_SERVER_BIN / config.yaml `gguf:` section (server_bin, startup_timeout_s,
    # extra_args, per-model `models:` overrides).
    # ────────────────────────────────────────────────────────────────────

    def _model_overrides(self, model_id: str) -> Dict[str, Any]:
        gguf_cfg = self._gguf_cfg()
        if gguf_cfg is not None and isinstance(getattr(gguf_cfg, "models", None), dict):
            entry = gguf_cfg.models.get(model_id)
            if isinstance(entry, ModelSpec):
                return entry.model_dump()
            return entry or {}
        return {}

    def _effective_spec(self, model_path: str, model_id: str, request: Optional[GenerateRequest] = None) -> Dict[str, Any]:
        """Resolve launch knobs: engine defaults < global config/env < ModelSpec < per-request metadata["gguf"]."""
        cfg = self.get_config()
        gguf_cfg = self._gguf_cfg()
        override = self._model_overrides(model_id)
        spec = ModelSpec.model_validate(override) if override else ModelSpec()
        if spec.engine not in SUPPORTED_ENGINES:
            raise ProviderError(
                "gguf",
                f"Unsupported engine '{spec.engine}' for model {model_id} (available: {', '.join(sorted(SUPPORTED_ENGINES))})",
            )
        extra_global = list(getattr(gguf_cfg, "extra_args", []) or [])
        eff: Dict[str, Any] = {
            "engine": spec.engine,
            "backend": spec.backend,
            "binary_path": spec.binary_path,
            "ctx_size": cfg["n_ctx"],
            "n_gpu_layers": cfg["n_gpu_layers"],
            "flash_attn": cfg["flash_attn"],
            "cache_type_k": cfg["cache_type_k"],
            "cache_type_v": cfg["cache_type_v"],
            "parallel": cfg["parallel"],
            "jinja": cfg["jinja"],
            "n_threads": cfg["n_threads"],
            "use_mlock": cfg["use_mlock"],
            "use_mmap": cfg["use_mmap"],
            "chat_template_file": None,
            "chat_template_kwargs": None,
            "reasoning_effort": None,
            "reasoning_budget": None,
            "draft_model": None,
            "spec_type": None,
            "extra_args": extra_global + list(spec.extra_args),
            "mmproj": None,
            "capabilities": list(spec.capabilities),
        }
        for field in _SAMPLING_FIELDS:
            eff[field] = None
        for field in _SPEC_FIELDS:
            val = getattr(spec, field)
            if val is not None:
                eff[field] = val
        if request is not None and isinstance(getattr(request, "metadata", None), dict):
            req_over = request.metadata.get("gguf")
            if isinstance(req_over, dict):
                for key in ("ctx_size", "n_gpu_layers", "flash_attn", "cache_type_k", "cache_type_v",
                            "parallel", "jinja", "n_threads", "use_mlock", "use_mmap",
                            "chat_template_kwargs", "extra_args", "capabilities",
                            "reasoning_effort", "reasoning_budget", "draft_model", "spec_type",
                            *_SAMPLING_FIELDS):
                    if req_over.get(key) is not None:
                        eff[key] = req_over[key]
        bundle = _find_bundle_for_path(model_path) or {}
        eff["mmproj"] = eff["mmproj"] or bundle.get("mmproj")
        if bundle.get("mmproj") and "vision" not in eff["capabilities"]:
            eff["capabilities"].append("vision")
        for key in ("chat_template_file", "mmproj", "draft_model"):
            eff[key] = _resolve_aux_path(eff.get(key), model_path)
        return eff

    @staticmethod
    def _sampling_from(eff: Dict[str, Any]) -> Dict[str, Any]:
        return {k: eff[k] for k in _SAMPLING_FIELDS if eff.get(k) is not None}

    def _build_args_for(self, model_path: str, eff: Dict[str, Any]):
        def make_args(port: int) -> list[str]:
            return build_server_args(
                model_path,
                n_ctx=eff["ctx_size"],
                n_gpu_layers=eff["n_gpu_layers"],
                flash_attn=eff["flash_attn"],
                cache_type_k=eff["cache_type_k"],
                cache_type_v=eff["cache_type_v"],
                parallel=eff["parallel"],
                jinja=eff["jinja"],
                n_threads=eff["n_threads"],
                use_mlock=eff["use_mlock"],
                use_mmap=eff["use_mmap"],
                mmproj=eff["mmproj"],
                chat_template_file=eff["chat_template_file"],
                chat_template_kwargs=eff["chat_template_kwargs"],
                reasoning_effort=eff.get("reasoning_effort"),
                reasoning_budget=eff.get("reasoning_budget"),
                draft_model=eff.get("draft_model"),
                spec_type=eff.get("spec_type"),
                extra_args=eff["extra_args"],
                port=port,
            )
        return make_args

    async def _ensure_loaded(self, model_meta: ModelMetadata, eff: Dict[str, Any]) -> None:
        """Start (or reuse) llama-server for the model. Lock held only around ensure."""
        try:
            from app.services.gguf_manager import validate_gguf_file
            vresult = validate_gguf_file(model_meta.path)
            if not vresult.get("valid"):
                raise ProviderError("gguf", f"Invalid GGUF file: {vresult.get('error', 'unknown')}")
        except ProviderError:
            raise
        except Exception:
            pass  # validation itself failed — let the server startup surface the real error

        gguf_cfg = self._gguf_cfg()
        server_bin = getattr(gguf_cfg, "server_bin", "") or ""
        try:
            requested_port = int(os.environ.get("GGUF_SERVER_PORT", "0") or 0)
        except ValueError:
            requested_port = 0
        startup_timeout = self._resolve_param("GGUF_STARTUP_TIMEOUT", getattr(gguf_cfg, "startup_timeout_s", 180), int)
        make_args = self._build_args_for(model_meta.path, eff)
        await self._manager.ensure(
            model_meta.path,
            make_args,
            server_bin=server_bin,
            binary_path=eff.get("binary_path") or "",
            requested_port=requested_port,
            startup_timeout_s=startup_timeout,
        )

    async def _resolve_meta(self, model_id: str) -> Optional[ModelMetadata]:
        models = await self.list_models()
        return next((m for m in models if m.id == model_id), None)

    def unload_model(self) -> None:
        """Stop the llama-server process (SIGTERM + background reap) and clear state."""
        self._manager.stop_now()
        lifecycle_for("gguf").mark_unloaded()

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        """Generate response (non-streaming)."""
        async with lifecycle_for("gguf").generation(request.model):
            model_meta = await self._resolve_meta(request.model)
            if not model_meta or not model_meta.path:
                raise ModelNotFoundError("gguf", f"Model {request.model} not found")
            try:
                eff = self._effective_spec(model_meta.path, model_meta.id, request)
                await self._ensure_loaded(model_meta, eff)
                payload = build_chat_payload(
                    request, stream=False, n_ctx=eff["ctx_size"],
                    capabilities=eff["capabilities"], model_name=os.path.basename(model_meta.path),
                    sampling=self._sampling_from(eff),
                )
                output = await self._manager.post_json(payload)
                choice = (output.get("choices") or [{}])[0]
                content = (choice.get("message") or {}).get("content") or ""
                return GenerateResponse(
                    content=content,
                    usage=output.get("usage", {}),
                    finish_reason=choice.get("finish_reason"),
                )
            except ProviderError as e:
                lifecycle_for("gguf").set_state("failed", str(e))
                raise
            except Exception as e:
                lifecycle_for("gguf").set_state("failed", str(e))
                raise ProviderError("gguf", f"Generation failed: {classify_llama_error(str(e))}")

    async def stream(self, request: GenerateRequest) -> AsyncGenerator[ModelEvent, None]:
        """Stream response (SSE from llama-server)."""
        async with lifecycle_for("gguf").generation(request.model):
            model_meta = await self._resolve_meta(request.model)
            if not model_meta or not model_meta.path:
                yield ModelEvent.error(f"Model {request.model} not found")
                return
            stream_gen = None
            try:
                eff = self._effective_spec(model_meta.path, model_meta.id, request)
                await self._ensure_loaded(model_meta, eff)
                yield ModelEvent.typing()
                payload = build_chat_payload(
                    request, stream=True, n_ctx=eff["ctx_size"],
                    capabilities=eff["capabilities"], model_name=os.path.basename(model_meta.path),
                    sampling=self._sampling_from(eff),
                )
                stream_gen = self._manager.stream_sse(payload)
                async for line in stream_gen:
                    chunk = parse_sse_line(line)
                    if chunk is None:
                        if (line or "").strip() == "data: [DONE]":
                            break
                        continue
                    if isinstance(chunk, dict) and chunk.get("error"):
                        yield ModelEvent.error(classify_llama_error(self._manager.stderr_tail(), json.dumps(chunk)))
                        return
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                    if reasoning:
                        yield ModelEvent.thinking(reasoning)
                    content = delta.get("content")
                    if content:
                        yield ModelEvent.token(content)
                yield ModelEvent.done()
            except ProviderError as e:
                lifecycle_for("gguf").set_state("failed", str(e))
                yield ModelEvent.error(_error_message(e))
            except Exception as e:
                lifecycle_for("gguf").set_state("failed", str(e))
                yield ModelEvent.error(classify_llama_error(self._manager.stderr_tail(), str(e)))
            finally:
                if stream_gen is not None:
                    try:
                        await stream_gen.aclose()
                    except Exception:
                        pass


def get_gguf_provider() -> GGUFProvider:
    # Runtime routes and chat must configure/use the same provider instance.
    from app.providers.factory import ProviderFactory
    return ProviderFactory.get_provider("gguf")
