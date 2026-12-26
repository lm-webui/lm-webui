"""Managed ``llama-server`` subprocess + OpenAI-compatible client for the text GGUF provider.

Replaces the in-process llama-cpp-python dependency: the model runs in a standalone
``llama-server`` binary (ggml-org/llama.cpp) bound to 127.0.0.1 so newer model
architectures only require updating the binary, not rebuilding a Python wheel.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, AsyncGenerator, Callable, Optional

import httpx

from app.core.error_handlers import ProviderError
from app.providers.schemas import GenerateRequest
from app.runtime.lifecycle import lifecycle_for

logger = logging.getLogger(__name__)

_HOST = "127.0.0.1"

CACHE_TYPES = {
    "f32", "f16", "bf16", "f8_e4m3",
    "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1",
}
# Cache types that do not require Flash Attention; any quantized KV cache does.
_UNQUANTIZED_CACHE = {"f16", "f32", "bf16"}

_RESERVED_PORTS: set[int] = set()
_SUPPORTS_API_KEY: dict[str, bool] = {}


# ── Pure helpers ───────────────────────────────────────────────────────────

def normalize_messages(messages: list[dict]) -> list[dict]:
    """Normalize chat messages for strict cross-family chat templates.

    - Merges all system/developer messages into one system message at index 0.
    - Merges consecutive same-role user/assistant messages.
    - Drops empty messages (unless they carry tool_calls or content parts).
    - Ensures at least one user message exists (system-only → user).
    Does not mutate the input list.
    """
    system_parts: list = []
    rest: list[dict] = []

    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role in ("system", "developer"):
            content = msg.get("content")
            if isinstance(content, str) and content.strip():
                system_parts.append(content)
            elif isinstance(content, list) and content:
                system_parts.extend(content)
            continue
        rest.append(dict(msg))

    def _is_empty(m: dict) -> bool:
        if m.get("tool_calls"):
            return False
        content = m.get("content")
        if isinstance(content, list) and content:
            return False
        if isinstance(content, str) and content.strip():
            return False
        return True

    def _merge_content(a: Any, b: Any) -> Any:
        if isinstance(a, list) or isinstance(b, list):
            la = a if isinstance(a, list) else ([{"type": "text", "text": a}] if a else [])
            lb = b if isinstance(b, list) else ([{"type": "text", "text": b}] if b else [])
            return list(la) + list(lb)
        sa = a if isinstance(a, str) else ("" if a is None else str(a))
        sb = b if isinstance(b, str) else ("" if b is None else str(b))
        return f"{sa}\n\n{sb}".strip() if (sa and sb) else (sa or sb)

    cleaned = [m for m in rest if not _is_empty(m)]

    merged: list[dict] = []
    for m in cleaned:
        if merged and merged[-1].get("role") == m.get("role") and m.get("role") in ("user", "assistant"):
            prev = merged[-1]
            prev["content"] = _merge_content(prev.get("content"), m.get("content"))
            if m.get("tool_calls"):
                prev["tool_calls"] = list(prev.get("tool_calls") or []) + list(m["tool_calls"])
            continue
        merged.append(m)

    out: list[dict] = []
    if system_parts:
        if all(isinstance(p, str) for p in system_parts):
            sys_content: Any = "\n\n".join(system_parts)
        else:
            sys_content = [
                p if isinstance(p, dict) else {"type": "text", "text": p}
                for p in system_parts
            ]
        out.append({"role": "system", "content": sys_content})
    out.extend(merged)

    if not any(m.get("role") == "user" for m in out):
        if len(out) == 1:
            out[0] = {**out[0], "role": "user"}
        elif not out:
            out = [{"role": "user", "content": ""}]
        else:
            out.append({"role": "user", "content": ""})
    return out


def _ngl_value(raw: Any) -> str:
    """llama-server's --gpu-layers requires a number; coerce -1/auto to 99 (all layers)."""
    v = str(raw).strip().lower() if raw is not None else "99"
    if v in ("", "auto", "all", "-1", "none"):
        return "99"
    return v


def _flash_attn_value(raw: Any) -> str:
    if isinstance(raw, bool):
        return "on" if raw else "off"
    v = (str(raw) if raw is not None else "auto").strip().lower()
    return v if v in ("on", "off", "auto") else "auto"


def _cache_type_value(raw: Any) -> str:
    v = (str(raw) if raw else "q8_0").strip().lower()
    return v if v in CACHE_TYPES else "q8_0"


def build_server_args(
    model_path: str,
    *,
    n_ctx: int = 8192,
    n_gpu_layers: Any = 99,
    flash_attn: Any = True,
    cache_type_k: str = "q8_0",
    cache_type_v: str = "q8_0",
    parallel: int = 1,
    jinja: bool = True,
    n_threads: int = 0,
    use_mlock: bool = False,
    use_mmap: bool = True,
    mmproj: Optional[str] = None,
    chat_template_file: Optional[str] = None,
    chat_template_kwargs: Optional[Any] = None,
    reasoning_effort: Optional[str] = None,
    reasoning_budget: Optional[int] = None,
    draft_model: Optional[str] = None,
    spec_type: Optional[str] = None,
    extra_args: Optional[list[str]] = None,
    host: str = _HOST,
    port: int = 0,
    api_key: Optional[str] = None,
) -> list[str]:
    """Build llama-server CLI args (without the binary). Pure."""
    ctk = _cache_type_value(cache_type_k)
    ctv = _cache_type_value(cache_type_v)
    fa = _flash_attn_value(flash_attn)
    # Quantized KV cache requires Flash Attention in llama.cpp (unless the user already forced it).
    if ctk not in _UNQUANTIZED_CACHE or ctv not in _UNQUANTIZED_CACHE:
        if fa == "off":
            logger.info("llama-server: cache_k=%s cache_v=%s requires Flash Attention; using --flash-attn on", ctk, ctv)
        fa = "on"

    try:
        parallel_n = max(1, int(parallel))
    except (TypeError, ValueError):
        parallel_n = 1

    args = [
        "--model", str(model_path),
        "--host", host,
        "--port", str(int(port)),
        "--ctx-size", str(int(n_ctx)),
        "--gpu-layers", _ngl_value(n_gpu_layers),
        "--flash-attn", fa,
        "--cache-type-k", ctk,
        "--cache-type-v", ctv,
        "--parallel", str(parallel_n),
    ]
    if jinja:
        args.append("--jinja")
    if n_threads and int(n_threads) > 0:
        args += ["--threads", str(int(n_threads))]
    if use_mlock:
        args.append("--mlock")
    if not use_mmap:
        args.append("--no-mmap")
    if mmproj:
        args += ["--mmproj", str(mmproj)]
    if chat_template_file:
        args += ["--chat-template-file", str(chat_template_file)]
    if chat_template_kwargs:
        try:
            payload = chat_template_kwargs if isinstance(chat_template_kwargs, str) else json.dumps(chat_template_kwargs)
            args += ["--chat-template-kwargs", payload]
        except (TypeError, ValueError):
            pass
    if reasoning_effort:
        args += ["--reasoning-effort", str(reasoning_effort)]
    if reasoning_budget is not None:
        args += ["--reasoning-budget", str(int(reasoning_budget))]
    if draft_model:
        args += ["--spec-draft-model", str(draft_model)]
    if spec_type:
        args += ["--spec-type", str(spec_type)]
    if api_key:
        args += ["--api-key", api_key]
    if extra_args:
        args += [str(a) for a in extra_args]
    return args


# Optional payload fields → capability required to forward them.
_OPTIONAL_FIELD_CAPS = {
    "tools": "tools",
    "tool_choice": "tools",
    "response_format": "tools",
    "reasoning_effort": "thinking",
    "chat_template_kwargs": "thinking",
}


_SAMPLING_KEYS = ("temperature", "top_p", "top_k", "min_p", "repeat_penalty")


def build_chat_payload(
    request: GenerateRequest,
    stream: bool = False,
    n_ctx: Optional[int] = None,
    capabilities: Optional[list[str]] = None,
    model_name: Optional[str] = None,
    sampling: Optional[dict] = None,
) -> dict:
    """OpenAI-compatible /v1/chat/completions payload. Pure; omits unset fields.

    ``capabilities`` gates optional OpenAI/llama-server fields so templates that reject
    them (e.g. custom tool/grammar formats) never receive them. None = no gating.
    ``sampling`` holds per-model card defaults (ModelSpec); applied after request fields
    and before per-request metadata overrides.
    """
    payload: dict[str, Any] = {
        "model": model_name or request.model,
        "messages": normalize_messages(request.messages),
        "stream": bool(stream),
    }
    max_tokens = getattr(request, "max_tokens", None)
    if max_tokens is not None:
        if n_ctx:
            max_tokens = min(int(max_tokens), max(1, int(n_ctx) - 1))
        payload["max_tokens"] = int(max_tokens)

    temperature = getattr(request, "temperature", None)
    if temperature is not None:
        payload["temperature"] = temperature
    top_p = getattr(request, "top_p", None)
    if top_p is not None:
        payload["top_p"] = top_p
    stop = getattr(request, "stop", None)
    if stop:
        payload["stop"] = stop

    if isinstance(sampling, dict):
        for key in _SAMPLING_KEYS:
            if sampling.get(key) is not None:
                payload[key] = sampling[key]

    meta = getattr(request, "metadata", None) or {}
    if isinstance(meta, dict):
        for key in _SAMPLING_KEYS:
            if meta.get(key) is not None:
                payload[key] = meta[key]
        # Optional OpenAI fields: only when explicitly provided/truthy and supported.
        for key in _OPTIONAL_FIELD_CAPS:
            val = meta.get(key)
            if not val:
                continue
            if capabilities is not None and _OPTIONAL_FIELD_CAPS[key] not in capabilities:
                continue
            payload[key] = val
    return payload


def _http_error_message(http_body: Optional[str]) -> str:
    if not http_body:
        return ""
    try:
        data = json.loads(http_body)
    except Exception:
        return http_body.strip()
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err)
        if err:
            return str(err)
        if data.get("message"):
            return str(data["message"])
    return str(data).strip()


_ARCH_RE = re.compile(r"unknown model architecture:\s*'([^']+)'")
_OOM_RE = re.compile(
    r"out of memory|failed to allocate|OutOfMemoryError|ggml_backend_alloc|"
    r"unable to allocate|not enough memory|alloc(?:ation)?\s+failed",
    re.IGNORECASE,
)
_CORRUPT_RE = re.compile(
    r"invalid magic|unknown model file type|invalid gguf|bad magic|"
    r"truncated|failed to read model|error reading model|failed to load model file",
    re.IGNORECASE,
)
_JINJA_RE = re.compile(r"(Jinja Exception:.*|(?:error|fail|invalid|exception)[^\n]*chat template|chat template[^\n]*(?:error|fail|parse|exception|invalid).*)", re.IGNORECASE)
_QTYPE_RE = re.compile(r"unknown type\s+\d+|unsupported tensor type|unknown gguf type|type\s+\d+\s+not supported", re.IGNORECASE)
_METAL_RE = re.compile(r"failed to create command queue|ggml_metal_init: error", re.IGNORECASE)
# Speculative draft-only architectures: not runnable as `--model`.
_DRAFT_ARCHS = {"dflash", "dspark"}


def classify_llama_error(text: str = "", http_body: Optional[str] = None) -> str:
    """Turn llama-server stderr/HTTP error text into an actionable message. Pure."""
    http_msg = _http_error_message(http_body)
    combined = "\n".join(p for p in (http_msg, text or "") if p).strip()

    m = _ARCH_RE.search(combined)
    if m:
        arch = m.group(1)
        if arch in _DRAFT_ARCHS:
            return (
                f"'{arch}' is a speculative draft model, not a standalone chat model. "
                "Load the target model instead and set gguf.models.<target>.draft_model "
                f"(path to this file) and spec_type (e.g. draft-{arch}) in config.yaml."
            )
        return (
            f"Model architecture '{arch}' is not supported by this llama-server build. "
            "Update llama-server to llama.cpp b13721 or newer (mainline inkling2_loop needs b12611+, "
            "qwen35 / Ternary Bonsai Q2_0 needs b11556+, muse-glimmer and spark2_5 b10828+), or set "
            "gguf.models.<id>.binary_path to a build/fork that has this architecture. Unsloth root "
            "Inkling-2 files need the Mainline_Support copies; fork-only quant types (PrismML "
            "PTQ1_0/PQ2_0, Puli TQ1_G) need the matching fork binary."
        )

    jinja_match = _JINJA_RE.search(combined)
    if jinja_match:
        lines = [ln.strip() for ln in combined.splitlines() if ln.strip()]
        jinja_line = next((ln for ln in lines if "Jinja Exception" in ln), None)
        jinja_line = jinja_line or jinja_match.group(1).strip()
        return f"Chat template error: {jinja_line}"

    if _QTYPE_RE.search(combined):
        return (
            "The model uses a tensor/quant type this llama-server build doesn't recognize "
            "(e.g. fork-only TQ1_G / PTQ1_0 / PQ2_0). Update llama-server, or set "
            "gguf.models.<id>.binary_path to the matching llama.cpp fork build. "
            f"Details: {combined.splitlines()[0][:200]}"
        )

    if _METAL_RE.search(combined):
        return (
            "Metal GPU initialization failed (llama.cpp b13665+ needs CoreGraphics on macOS 14 to "
            "find the Metal device). If the backend launched llama-server directly, disable Metal "
            "for this model with gguf.models.<id>.extra_args: ['--device', 'none'] (CPU), or upgrade macOS."
        )

    if _OOM_RE.search(combined):
        return (
            "Not enough memory (VRAM/RAM) to load the model. Try lowering ctx_size (n_ctx), "
            "enabling KV cache quantization (q8_0), reducing n_gpu_layers, or using a smaller quant. "
            f"Details: {combined.splitlines()[0][:200]}"
        )

    if _CORRUPT_RE.search(combined):
        return (
            "The model file may be corrupt or incomplete — try re-downloading it. "
            f"Details: {combined.splitlines()[0][:200]}"
        )

    tail = " | ".join(ln.strip() for ln in combined.splitlines() if ln.strip()[-1:] and ln.strip())[-600:]
    return tail or "llama-server failed with an unknown error"


def _require_executable(label: str, path: str) -> str:
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        raise ProviderError(
            "gguf",
            f"{label} points to a missing or non-executable llama-server binary: {path}. "
            "Fix it or unset it to fall back to auto-detection (PATH, ~/.lmwebui/bin).",
        )
    return path


def resolve_server_bin(configured: str = "", preferred: str = "") -> str:
    """Find llama-server: per-model binary_path → LLAMA_SERVER_BIN → config → PATH → $LMWEBUI_HOME/bin.

    Explicitly set paths that are not executable fail loudly instead of silently falling through.
    """
    searched: list[str] = []
    if preferred and preferred.strip():
        preferred = preferred.strip()
        searched.append(f"model binary_path={preferred}")
        return _require_executable("Per-model binary_path", preferred)
    env_bin = os.environ.get("LLAMA_SERVER_BIN", "").strip()
    if env_bin:
        searched.append(f"LLAMA_SERVER_BIN={env_bin}")
        return _require_executable("LLAMA_SERVER_BIN", env_bin)
    if configured and configured.strip():
        configured = configured.strip()
        searched.append(configured)
        return _require_executable("Config gguf.server_bin", configured)
    which = shutil.which("llama-server") or shutil.which("llama-server.exe")
    if which:
        return which
    searched.append("PATH (llama-server)")
    bin_name = "llama-server.exe" if os.name == "nt" else "llama-server"
    home_bin = Path(os.environ.get("LMWEBUI_HOME", str(Path.home() / ".lmwebui"))) / "bin" / bin_name
    searched.append(str(home_bin))
    if home_bin.is_file() and os.access(home_bin, os.X_OK):
        return str(home_bin)
    raise ProviderError(
        "gguf",
        "llama-server binary not found. Searched: " + ", ".join(searched) +
        ". Set LLAMA_SERVER_BIN=/path/to/llama-server or install llama.cpp "
        "(https://github.com/ggml-org/llama.cpp/releases).",
    )


def server_env() -> dict:
    """Environment for every llama-server child (text and vision)."""
    env = os.environ.copy()
    # macOS 14 workaround: llama.cpp b13665+ stopped linking MetalKit/CoreGraphics, and on
    # macOS 14 MTLCreateSystemDefaultDevice returns nil unless CoreGraphics is loaded
    # ("failed to create command queue"). Preloading the framework restores Metal; harmless
    # on other macOS versions (see ollama/ollama#20870).
    if sys.platform == "darwin":
        cg = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
        existing = env.get("DYLD_INSERT_LIBRARIES", "")
        if cg not in existing:
            env["DYLD_INSERT_LIBRARIES"] = f"{existing}:{cg}" if existing else cg
    return env


def server_version(path: str) -> str:
    """First line of ``llama-server --version`` (e.g. 'version: 1.2.0-dev (build 13721, ...)'), or ''."""
    try:
        res = subprocess.run(
            [path, "--version"], capture_output=True, text=True, errors="replace", timeout=5,
            env=server_env(),
        )
        lines = (res.stdout or res.stderr or "").strip().splitlines()
        return lines[0].strip() if lines else ""
    except Exception:
        return ""


def allocate_port(requested: int = 0, forbidden: Optional[set[int]] = None) -> int:
    """Reserve a loopback port: explicit (validated) or ephemeral. Registers it in-process."""
    forbidden = set(forbidden or ())
    if requested:
        port = int(requested)
        if port < 1024 or port > 65535 or port in forbidden or port in _RESERVED_PORTS:
            raise ProviderError(
                "gguf",
                f"Configured GGUF port {port} is invalid, privileged, or already in use/reserved",
            )
        _RESERVED_PORTS.add(port)
        return port
    # ponytail: bind-0 then close leaves a tiny TOCTOU window; bind failure retries with a new port.
    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((_HOST, 0))
            port = s.getsockname()[1]
        if port not in _RESERVED_PORTS and port not in forbidden:
            _RESERVED_PORTS.add(port)
            return port
    raise ProviderError("gguf", "Could not allocate a free local port for llama-server")


def release_port(port: int) -> None:
    _RESERVED_PORTS.discard(port)


def _supports_api_key(server_bin: str) -> bool:
    if server_bin in _SUPPORTS_API_KEY:
        return _SUPPORTS_API_KEY[server_bin]
    supported = False
    try:
        res = subprocess.run(
            [server_bin, "--help"], capture_output=True, text=True,
            errors="replace", timeout=5,
        )
        supported = "--api-key" in ((res.stdout or "") + (res.stderr or ""))
    except Exception:
        supported = False
    _SUPPORTS_API_KEY[server_bin] = supported
    return supported


class LlamaServerManager:
    """Owns one managed llama-server subprocess (independent per text/vision instance)."""

    def __init__(
        self,
        name: str = "gguf",
        forbidden_ports: Optional[set[int]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        spawn: Optional[Callable[[list[str]], Any]] = None,
    ):
        self.name = name
        self._forbidden = set(forbidden_ports or ())
        self._transport = transport  # httpx.MockTransport in tests
        self._spawn = spawn
        self._proc: Any = None
        self._port = 0
        self._token = ""
        self._model_path = ""
        self._fingerprint: Optional[str] = None
        self._stderr: deque[str] = deque(maxlen=200)
        self._drain_task: Optional[asyncio.Task] = None
        self._client: Optional[httpx.AsyncClient] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._lock = asyncio.Lock()

    # ── state ──
    @property
    def running(self) -> bool:
        return self._proc is not None and getattr(self._proc, "returncode", 0) is None

    @property
    def port(self) -> int:
        return self._port

    @property
    def model_path(self) -> str:
        return self._model_path if self.running else ""

    @property
    def base_url(self) -> str:
        return f"http://{_HOST}:{self._port}/v1"

    def stderr_tail(self, n: int = 40) -> str:
        return "\n".join(list(self._stderr)[-n:])

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._token}"} if self._token else {}

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(transport=self._transport)
        return self._client

    async def _healthy(self, port: int, timeout: float = 3.0) -> bool:
        try:
            resp = await self._get_client().get(
                f"http://{_HOST}:{port}/health", headers=self._headers(),
                timeout=httpx.Timeout(timeout),
            )
            return resp.status_code == 200
        except Exception:
            return False

    async def _default_spawn(self, argv: list[str]):
        return await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            env=server_env(),
        )

    async def _drain(self, proc: Any) -> None:
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                if isinstance(line, bytes):
                    line = line.decode("utf-8", errors="replace")
                self._stderr.append(line.rstrip())
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    # ── lifecycle ──
    async def ensure(
        self,
        model_path: str,
        make_args: Callable[[int], list[str]],
        *,
        server_bin: str = "",
        binary_path: str = "",
        requested_port: int = 0,
        startup_timeout_s: int = 180,
        poll_interval: float = 0.25,
    ) -> tuple[int, str]:
        """Ensure llama-server is running with this model/args; returns (port, token)."""
        async with self._lock:
            self._loop = asyncio.get_running_loop()
            bin_path = resolve_server_bin(configured=server_bin, preferred=binary_path)
            try:
                fingerprint = json.dumps([bin_path, int(requested_port or 0)] + make_args(0), sort_keys=True)
            except Exception as e:
                raise ProviderError("gguf", f"Invalid llama-server arguments: {e}")

            if self.running and self._fingerprint == fingerprint and await self._healthy(self._port):
                return self._port, self._token

            if self._proc is not None:
                await self._stop_locked()

            supports_key = await asyncio.to_thread(_supports_api_key, bin_path)
            last_error: Optional[ProviderError] = None
            attempts = 3 if not requested_port else 1
            for attempt in range(attempts):
                use_port = requested_port if attempt == 0 else 0
                port = allocate_port(use_port, self._forbidden)
                token = secrets.token_urlsafe(32) if supports_key else ""
                self._token = token
                args = make_args(port)
                if token and "--api-key" not in args:
                    args = args + ["--api-key", token]
                argv = [bin_path] + args
                self._stderr.clear()
                try:
                    spawn = self._spawn or self._default_spawn
                    proc = await spawn(argv)
                except Exception as e:
                    release_port(port)
                    raise ProviderError("gguf", f"Failed to launch llama-server: {e}")
                self._proc = proc
                self._port = port
                self._model_path = model_path
                self._drain_task = asyncio.create_task(self._drain(proc))

                ok, err = await self._wait_ready(port, proc, startup_timeout_s, poll_interval)
                if ok:
                    self._fingerprint = fingerprint
                    lifecycle_for(self.name).set_model(os.path.basename(model_path))
                    logger.info("llama-server ready for %s on %s:%s", os.path.basename(model_path), _HOST, port)
                    return port, token

                # failed — classify, maybe retry on bind failure
                tail = self.stderr_tail()
                await self._stop_locked()
                err_text = (tail + "\n" + (err or "")).strip()
                if attempt < attempts - 1 and re.search(r"couldn't bind|address already in use|failed to bind", err_text, re.IGNORECASE):
                    logger.warning("llama-server bind failed on port %s, retrying with a new port", port)
                    last_error = ProviderError("gguf", classify_llama_error(err_text),
                                               details={"stderr_tail": self.stderr_tail(20)})
                    continue
                raise ProviderError("gguf", classify_llama_error(err_text),
                                    details={"stderr_tail": self.stderr_tail(20)})
            raise last_error or ProviderError("gguf", "Failed to start llama-server")

    async def _wait_ready(self, port: int, proc: Any, timeout_s: int, poll_interval: float) -> tuple[bool, str]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(1, timeout_s)
        while True:
            returncode = getattr(proc, "returncode", None)
            if returncode is not None:
                await self._flush_drain()
                return False, f"llama-server exited with code {returncode}"
            if await self._healthy(port, timeout=min(3.0, max(0.5, poll_interval * 4))):
                return True, ""
            if loop.time() >= deadline:
                return False, f"llama-server did not become healthy within {timeout_s}s"
            await asyncio.sleep(poll_interval)

    async def _flush_drain(self) -> None:
        task = self._drain_task
        if task is None or task.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
        except Exception:
            pass

    async def _stop_locked(self) -> None:
        proc, self._proc = self._proc, None
        drain, self._drain_task = self._drain_task, None
        if proc is not None and getattr(proc, "returncode", 0) is None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=10)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5)
                except Exception:
                    pass
            except Exception:
                pass
        if drain is not None and not drain.done():
            drain.cancel()
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None
        if self._port:
            release_port(self._port)
        self._port = 0
        self._token = ""
        self._model_path = ""
        self._fingerprint = None
        lifecycle_for(self.name).mark_unloaded()

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_locked()

    def stop_now(self) -> None:
        """Synchronous stop for route/shutdown hooks: SIGTERM + wait 10s + SIGKILL in a daemon thread."""
        proc, self._proc = self._proc, None
        if proc is not None and getattr(proc, "returncode", 0) is None:
            try:
                proc.terminate()
            except Exception:
                pass

            def _reap(p=proc):
                # asyncio Process.wait() is a coroutine; poll the returncode the loop's watcher updates.
                deadline = time.monotonic() + 10
                while getattr(p, "returncode", None) is None and time.monotonic() < deadline:
                    time.sleep(0.1)
                if getattr(p, "returncode", None) is None:
                    try:
                        p.kill()
                    except Exception:
                        pass
                    deadline = time.monotonic() + 5
                    while getattr(p, "returncode", None) is None and time.monotonic() < deadline:
                        time.sleep(0.1)

            threading.Thread(target=_reap, daemon=True).start()
        drain, self._drain_task = self._drain_task, None
        client, self._client = self._client, None
        loop, self._loop = self._loop, None
        if drain is not None or client is not None:
            def _cleanup():
                if drain is not None and not drain.done():
                    drain.cancel()
                if client is not None:
                    asyncio.ensure_future(client.aclose())
            if loop is not None and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(_cleanup)
                except RuntimeError:
                    pass  # loop closed between check and call
        if self._port:
            release_port(self._port)
        self._port = 0
        self._token = ""
        self._model_path = ""
        self._fingerprint = None
        lifecycle_for(self.name).mark_unloaded()

    # ── HTTP client ──
    def _assert_running(self) -> None:
        if not self.running:
            raise ProviderError("gguf", "Model is not loaded in llama-server")

    async def post_json(self, payload: dict, timeout: float = 600.0) -> dict:
        self._assert_running()
        client = self._get_client()
        url = f"{self.base_url}/chat/completions"
        try:
            resp = await client.post(
                url, json=payload, headers=self._headers(),
                timeout=httpx.Timeout(10.0, read=timeout),
            )
        except httpx.HTTPError as e:
            raise ProviderError("gguf", classify_llama_error(self.stderr_tail(), str(e)))
        if resp.status_code != 200:
            raise ProviderError(
                "gguf", "Generation failed: " + classify_llama_error(self.stderr_tail(), resp.text),
                details={"stderr_tail": self.stderr_tail(20)},
            )
        try:
            return resp.json()
        except Exception as e:
            raise ProviderError("gguf", f"Invalid response from llama-server: {e}")

    async def stream_sse(self, payload: dict) -> AsyncGenerator[str, None]:
        """Yield raw SSE lines from /v1/chat/completions."""
        self._assert_running()
        client = self._get_client()
        url = f"{self.base_url}/chat/completions"
        try:
            async with client.stream(
                "POST", url, json=payload, headers=self._headers(),
                timeout=httpx.Timeout(10.0, read=None),
            ) as resp:
                if resp.status_code != 200:
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    raise ProviderError(
                        "gguf", "Generation failed: " + classify_llama_error(self.stderr_tail(), body),
                        details={"stderr_tail": self.stderr_tail(20)},
                    )
                async for line in resp.aiter_lines():
                    yield line
        except ProviderError:
            raise
        except httpx.HTTPError as e:
            raise ProviderError("gguf", classify_llama_error(self.stderr_tail(), str(e)))


def parse_sse_line(line: str) -> Optional[dict]:
    """Parse one SSE line into an OpenAI chunk dict; None for non-data/[DONE] lines."""
    line = (line or "").strip()
    if not line.startswith("data:"):
        return None
    data = line[5:].strip()
    if not data or data == "[DONE]":
        return None
    try:
        return json.loads(data)
    except Exception:
        return None
