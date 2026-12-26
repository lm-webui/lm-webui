"""llama-server GGUF refactor: pure helpers + manager lifecycle + HTTP client (no GPU).

Run: python backend/tests/unit/test_gguf_llama_server.py  (no pytest required)
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import httpx  # noqa: E402

from app.core.error_handlers import ProviderError  # noqa: E402
from app.providers.local import llama_server  # noqa: E402
from app.providers.local.llama_server import (  # noqa: E402
    LlamaServerManager,
    allocate_port,
    build_chat_payload,
    build_server_args,
    classify_llama_error,
    normalize_messages,
    parse_sse_line,
    release_port,
    resolve_server_bin,
)
from app.providers.schemas import GenerateRequest  # noqa: E402


# ── normalize_messages ────────────────────────────────────────────────────

def test_normalize_merges_systems_and_developers():
    msgs = [
        {"role": "system", "content": "A"},
        {"role": "user", "content": "hi"},
        {"role": "developer", "content": "B"},
        {"role": "assistant", "content": "hello"},
    ]
    out = normalize_messages(msgs)
    assert out[0] == {"role": "system", "content": "A\n\nB"}, out
    assert [m["role"] for m in out] == ["system", "user", "assistant"]
    assert msgs[0]["role"] == "system" and len(msgs) == 4  # input not mutated


def test_normalize_merges_consecutive_same_role():
    out = normalize_messages([
        {"role": "user", "content": "one"},
        {"role": "user", "content": "two"},
        {"role": "assistant", "content": "a"},
        {"role": "assistant", "content": "b"},
    ])
    assert out == [
        {"role": "user", "content": "one\n\ntwo"},
        {"role": "assistant", "content": "a\n\nb"},
    ], out


def test_normalize_drops_empty_but_keeps_tool_calls():
    out = normalize_messages([
        {"role": "system", "content": "   "},
        {"role": "user", "content": ""},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
        {"role": "user", "content": "real"},
    ])
    assert out == [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
        {"role": "user", "content": "real"},
    ], out


def test_normalize_system_only_becomes_user():
    out = normalize_messages([{"role": "system", "content": "answer politely"}])
    assert out == [{"role": "user", "content": "answer politely"}], out


# ── build_server_args ─────────────────────────────────────────────────────

def test_args_basic_flags():
    args = build_server_args("/m/model.gguf", n_ctx=4096, n_gpu_layers="auto",
                             flash_attn=True, parallel=1, jinja=True, port=8123)
    joined = " ".join(args)
    assert args[args.index("--model") + 1] == "/m/model.gguf"
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert args[args.index("--port") + 1] == "8123"
    assert args[args.index("--ctx-size") + 1] == "4096"
    assert args[args.index("--gpu-layers") + 1] == "99"
    assert args[args.index("--parallel") + 1] == "1"
    assert "--jinja" in args
    assert "--mmproj" not in args
    assert "--chat-template-file" not in args
    assert "127.0.0.1" in joined


def test_args_flash_attn_forced_with_quantized_kv():
    # quantized cache forces FA on even when caller asked off
    args = build_server_args("/m.gguf", flash_attn=False, cache_type_k="q8_0", cache_type_v="q8_0")
    assert args[args.index("--flash-attn") + 1] == "on"
    # f16/bf16 KV respects explicit off
    args = build_server_args("/m.gguf", flash_attn=False, cache_type_k="f16", cache_type_v="f16")
    assert args[args.index("--flash-attn") + 1] == "off"
    args = build_server_args("/m.gguf", flash_attn=False, cache_type_k="bf16", cache_type_v="bf16")
    assert args[args.index("--flash-attn") + 1] == "off"
    # invalid cache type falls back to q8_0
    args = build_server_args("/m.gguf", cache_type_k="bogus", cache_type_v="")
    assert args[args.index("--cache-type-k") + 1] == "q8_0"
    assert args[args.index("--cache-type-v") + 1] == "q8_0"


def test_args_optional_flags():
    args = build_server_args(
        "/m.gguf",
        mmproj="/m/mmproj.gguf",
        chat_template_file="/m/tpl.jinja",
        chat_template_kwargs={"enable_thinking": False},
        extra_args=["--no-warmup"],
        api_key="tok",
        n_gpu_layers=-1,
    )
    assert args[args.index("--mmproj") + 1] == "/m/mmproj.gguf"
    assert args[args.index("--chat-template-file") + 1] == "/m/tpl.jinja"
    assert json.loads(args[args.index("--chat-template-kwargs") + 1]) == {"enable_thinking": False}
    assert args[args.index("--api-key") + 1] == "tok"
    assert args[-1] == "--no-warmup"
    assert args[args.index("--gpu-layers") + 1] == "99"


# ── build_chat_payload ────────────────────────────────────────────────────

def test_payload_omits_unset_and_gates_optional():
    req = GenerateRequest(model="m", messages=[{"role": "user", "content": "hi"}],
                          max_tokens=128, temperature=0.2)
    p = build_chat_payload(req, stream=True)
    assert p["stream"] is True and p["max_tokens"] == 128 and p["temperature"] == 0.2
    assert "top_p" not in p and "stop" not in p and "tools" not in p
    assert "response_format" not in p
    req2 = GenerateRequest(model="m", messages=[{"role": "user", "content": "hi"}],
                           metadata={"top_k": 40, "tools": [{"type": "function"}], "reasoning_effort": None})
    p2 = build_chat_payload(req2, stream=False)
    assert p2["top_k"] == 40 and "tools" in p2 and "reasoning_effort" not in p2


# ── classify_llama_error ──────────────────────────────────────────────────

def test_classify_arch():
    msg = classify_llama_error("llama_model_load: error loading model: unknown model architecture: 'spark2_5'")
    assert "spark2_5" in msg and "llama-server" in msg and "b10828" in msg
    assert "corrupt" not in msg.lower()


def test_classify_jinja():
    raw = "srv  log_server_r: request: POST /v1/chat/completions 127.0.0.1\n" \
          "Jinja Exception: System message must be at the beginning"
    msg = classify_llama_error(raw)
    assert "Jinja Exception: System message must be at the beginning" in msg


def test_classify_oom():
    msg = classify_llama_error("ggml_backend_alloc: failed to allocate buffer of size 123")
    assert "n_ctx" in msg and "n_gpu_layers" in msg
    msg2 = classify_llama_error("", json.dumps({"error": {"message": "CUDA error: out of memory"}}))
    assert "n_ctx" in msg2


def test_classify_corrupt_only_for_genuine_header_errors():
    msg = classify_llama_error("error loading model: invalid magic characters")
    assert "corrupt" in msg.lower()
    plain = classify_llama_error("some unrelated warning")
    assert "corrupt" not in plain.lower() and "some unrelated warning" in plain


def test_resolve_server_bin_missing_error():
    orig_which, orig_env, orig_home = llama_server.shutil.which, os.environ.get("LLAMA_SERVER_BIN"), os.environ.get("LMWEBUI_HOME")
    try:
        llama_server.shutil.which = lambda name: None
        os.environ["LLAMA_SERVER_BIN"] = "/definitely/not/here/llama-server"
        os.environ["LMWEBUI_HOME"] = "/definitely/not/here"
        try:
            resolve_server_bin("/also/not/here")
            assert False, "expected ProviderError"
        except ProviderError as e:
            assert "LLAMA_SERVER_BIN" in str(e) and "'provider': 'gguf'" in str(e)
    finally:
        llama_server.shutil.which = orig_which
        if orig_env is None:
            os.environ.pop("LLAMA_SERVER_BIN", None)
        else:
            os.environ["LLAMA_SERVER_BIN"] = orig_env
        if orig_home is None:
            os.environ.pop("LMWEBUI_HOME", None)
        else:
            os.environ["LMWEBUI_HOME"] = orig_home


def test_allocate_port_rules():
    p = allocate_port(0, {7070, 8081})
    assert 1024 <= p <= 65535
    release_port(p)
    try:
        allocate_port(7070, {7070, 8081})
        assert False, "forbidden port must raise"
    except ProviderError:
        pass
    try:
        allocate_port(80, set())
        assert False, "privileged port must raise"
    except ProviderError:
        pass


# ── lifecycle fakes ───────────────────────────────────────────────────────

class _FakeStderr:
    def __init__(self, lines=()):
        self._lines = [l.encode() if isinstance(l, str) else l for l in lines]

    async def readline(self):
        return self._lines.pop(0) if self._lines else b""


class _FakeProc:
    def __init__(self, exit_code=None, stderr_lines=()):
        self.returncode = exit_code if exit_code is not None else None
        self.stderr = _FakeStderr(stderr_lines)
        self.terminated = False
        self.killed = False
        self._evt = asyncio.Event()
        if self.returncode is not None:
            self._evt.set()

    async def wait(self):
        await self._evt.wait()
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15
        self._evt.set()

    def kill(self):
        self.killed = True
        self.returncode = -9
        self._evt.set()


def _health_ok(request):
    return httpx.Response(200, json={"status": "ok"})


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


_ORIG_SUPPORTS_KEY = llama_server._supports_api_key


def _patch_supports_key(value):
    llama_server._supports_api_key = lambda b: value


def test_lifecycle_health_no_restart_and_stop():
    async def scenario():
        procs = []

        async def fake_spawn(argv):
            p = _FakeProc()
            p.argv = argv
            procs.append(p)
            return p

        mgr = LlamaServerManager(transport=httpx.MockTransport(_health_ok), spawn=fake_spawn)
        port, _ = await mgr.ensure("/m/a.gguf", lambda port: build_server_args("/m/a.gguf", port=port),
                                   server_bin=sys.executable, startup_timeout_s=5)
        assert mgr.running and port > 0 and port == mgr.port
        assert procs[0].argv[procs[0].argv.index("--port") + 1] == str(port)
        # same args → no restart
        await mgr.ensure("/m/a.gguf", lambda port: build_server_args("/m/a.gguf", port=port),
                         server_bin=sys.executable, startup_timeout_s=5)
        assert len(procs) == 1
        # changed args → restart, old proc terminated
        await mgr.ensure("/m/a.gguf", lambda port: build_server_args("/m/a.gguf", port=port, n_ctx=2048),
                         server_bin=sys.executable, startup_timeout_s=5)
        assert len(procs) == 2 and procs[0].terminated
        await mgr.stop()
        assert not mgr.running and procs[1].terminated
        assert mgr.port == 0

    _run(scenario())


def test_lifecycle_early_exit_classified():
    async def scenario():
        async def fake_spawn(argv):
            return _FakeProc(exit_code=1, stderr_lines=[
                "llama_model_load: error loading model: unknown model architecture: 'spark2_5'",
            ])

        def dead_health(request):
            return httpx.Response(503, json={"error": "loading"})

        mgr = LlamaServerManager(transport=httpx.MockTransport(dead_health), spawn=fake_spawn)
        try:
            await mgr.ensure("/m/x.gguf", lambda port: build_server_args("/m/x.gguf", port=port),
                             server_bin=sys.executable, startup_timeout_s=5)
            assert False, "expected ProviderError"
        except ProviderError as e:
            assert "spark2_5" in str(e) and "'provider': 'gguf'" in str(e)
        assert not mgr.running

    _run(scenario())


def test_lifecycle_bind_retry_ephemeral():
    async def scenario():
        calls = {"n": 0}

        async def fake_spawn(argv):
            calls["n"] += 1
            if calls["n"] == 1:
                return _FakeProc(exit_code=1, stderr_lines=["couldn't bind HTTP server socket"])
            return _FakeProc()

        mgr = LlamaServerManager(transport=httpx.MockTransport(_health_ok), spawn=fake_spawn)
        port, _ = await mgr.ensure("/m/b.gguf", lambda port: build_server_args("/m/b.gguf", port=port),
                                   server_bin=sys.executable, startup_timeout_s=5)
        assert calls["n"] == 2 and mgr.running and port > 0
        await mgr.stop()

    _run(scenario())


def test_manager_post_json_and_sse():
    async def scenario():
        def handler(request):
            body = json.loads(request.content)
            if request.url.path == "/v1/chat/completions" and not body.get("stream"):
                return httpx.Response(200, json={
                    "choices": [{"message": {"content": "hi there"}, "finish_reason": "stop"}],
                    "usage": {"total_tokens": 5},
                })
            if request.url.path == "/v1/chat/completions" and body.get("stream"):
                chunks = [
                    {"choices": [{"delta": {"content": "hel"}}]},
                    {"choices": [{"delta": {"content": "lo"}}]},
                ]
                raw = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
                return httpx.Response(200, content=raw.encode())
            if request.url.path == "/v1/chat/completions":
                return httpx.Response(500, json={"error": {"message": "Jinja Exception: boom"}})
            return httpx.Response(404)

        mgr = LlamaServerManager(transport=httpx.MockTransport(handler))
        mgr._proc = _FakeProc()
        mgr._port = 59999
        out = await mgr.post_json({"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        assert out["choices"][0]["message"]["content"] == "hi there"

        lines = [line async for line in mgr.stream_sse({"model": "m", "messages": [], "stream": True})]
        parsed = [parse_sse_line(l) for l in lines]
        tokens = [c["choices"][0]["delta"]["content"] for c in parsed if c]
        assert tokens == ["hel", "lo"]
        assert parse_sse_line("data: [DONE]") is None

        # HTTP error classified
        def err_handler(request):
            return httpx.Response(500, json={"error": {"message": "Jinja Exception: System message must be at the beginning"}})

        mgr2 = LlamaServerManager(transport=httpx.MockTransport(err_handler))
        mgr2._proc = _FakeProc()
        mgr2._port = 59999
        try:
            await mgr2.post_json({"model": "m", "messages": []})
            assert False, "expected ProviderError"
        except ProviderError as e:
            assert "Jinja Exception" in str(e)

        # aclose after consumption is safe / idempotent
        stream = mgr.stream_sse({"model": "m", "messages": [], "stream": True})
        consumed = [line async for line in stream]
        assert any(l.startswith("data:") for l in consumed)
        await stream.aclose()
        for m in (mgr, mgr2):
            if m._client is not None:
                await m._client.aclose()
                m._client = None

    _run(scenario())


def test_lifecycle_api_key_sent_when_supported():
    async def scenario():
        seen_headers = []

        def handler(request):
            seen_headers.append(request.headers.get("authorization"))
            return httpx.Response(200, json={"status": "ok"})

        async def fake_spawn(argv):
            assert "--api-key" in argv
            return _FakeProc()

        _patch_supports_key(True)
        mgr = LlamaServerManager(transport=httpx.MockTransport(handler), spawn=fake_spawn)
        _, token = await mgr.ensure("/m/c.gguf", lambda port: build_server_args("/m/c.gguf", port=port),
                                    server_bin=sys.executable, startup_timeout_s=5)
        assert token and seen_headers and seen_headers[-1] == f"Bearer {token}"
        await mgr.stop()

    try:
        _run(scenario())
    finally:
        llama_server._supports_api_key = _ORIG_SUPPORTS_KEY


class _SlowProc(_FakeProc):
    def __init__(self):
        super().__init__()
        self.kill_called = False

    def terminate(self):
        self.terminated = True
        import threading

        def _finish():
            self.returncode = -15

        threading.Timer(0.15, _finish).start()

    def kill(self):
        self.kill_called = True
        super().kill()


def test_stop_now_waits_for_graceful_exit_before_kill():
    mgr = LlamaServerManager()
    slow = _SlowProc()
    mgr._proc = slow
    mgr.stop_now()
    assert slow.terminated
    time.sleep(0.4)
    assert slow.returncode == -15 and not slow.kill_called


def test_fingerprint_includes_requested_port():
    async def scenario():
        procs = []

        async def fake_spawn(argv):
            p = _FakeProc()
            procs.append(p)
            return p

        mgr = LlamaServerManager(transport=httpx.MockTransport(_health_ok), spawn=fake_spawn)
        await mgr.ensure("/m/p.gguf", lambda port: build_server_args("/m/p.gguf", port=port),
                         server_bin=sys.executable, requested_port=45661, startup_timeout_s=5)
        assert len(procs) == 1 and mgr.port == 45661
        await mgr.ensure("/m/p.gguf", lambda port: build_server_args("/m/p.gguf", port=port),
                         server_bin=sys.executable, requested_port=45662, startup_timeout_s=5)
        assert len(procs) == 2 and procs[0].terminated and mgr.port == 45662
        await mgr.stop()

    _run(scenario())


def test_resolve_server_bin_precedence_and_explicit_errors():
    orig_env = os.environ.get("LLAMA_SERVER_BIN")
    try:
        os.environ["LLAMA_SERVER_BIN"] = sys.executable
        # per-model binary_path wins over env
        assert resolve_server_bin(configured="/bin/sh", preferred=sys.executable) == sys.executable
        # env wins over configured
        assert resolve_server_bin(configured="/bin/sh") == sys.executable
        # env set but missing → loud error, no silent fallthrough
        os.environ["LLAMA_SERVER_BIN"] = "/no/such/llama-server"
        try:
            resolve_server_bin(configured=sys.executable)
            assert False, "expected ProviderError"
        except ProviderError as e:
            assert "/no/such/llama-server" in str(e) and "LLAMA_SERVER_BIN" in str(e)
        # bad per-model binary_path fails even when env is valid
        os.environ["LLAMA_SERVER_BIN"] = sys.executable
        try:
            resolve_server_bin(preferred="/no/such/bin")
            assert False, "expected ProviderError"
        except ProviderError as e:
            assert "binary_path" in str(e)
    finally:
        if orig_env is None:
            os.environ.pop("LLAMA_SERVER_BIN", None)
        else:
            os.environ["LLAMA_SERVER_BIN"] = orig_env


def test_payload_clamps_max_tokens_to_ctx():
    req = GenerateRequest(model="m", messages=[{"role": "user", "content": "hi"}], max_tokens=99999)
    assert build_chat_payload(req, n_ctx=100)["max_tokens"] == 99
    assert build_chat_payload(req)["max_tokens"] == 99999


def test_classify_unrelated_with_benign_chat_template_line():
    raw = "srv  load_model: using chat template from model\nsrv  load_model: failed to load model 'x.gguf'"
    msg = classify_llama_error(raw)
    assert "Chat template error" not in msg


def test_gguf_config_request_accepts_parallel_and_jinja():
    from app.routes.gguf import GGUFConfigRequest
    req = GGUFConfigRequest(parallel=2, jinja=False)
    payload = {k: v for k, v in req.model_dump().items() if v is not None}
    assert payload == {"parallel": 2, "jinja": False}


def test_args_threads_mlock_mmap_flags():
    args = build_server_args("/m.gguf", n_threads=8, use_mlock=True, use_mmap=False)
    assert args[args.index("--threads") + 1] == "8"
    assert "--mlock" in args and "--no-mmap" in args
    default = build_server_args("/m.gguf")
    assert "--threads" not in default and "--mlock" not in default and "--no-mmap" not in default


def test_payload_capability_gating_and_model_alias():
    meta = {"tools": [{"type": "function"}], "tool_choice": "auto",
            "response_format": {"type": "json_object"}, "reasoning_effort": "low",
            "chat_template_kwargs": {"enable_thinking": False}}
    req = GenerateRequest(model="bundle", messages=[{"role": "user", "content": "hi"}], metadata=meta)
    # chat-only: all gated fields dropped
    p0 = build_chat_payload(req, capabilities=["chat"])
    assert not any(k in p0 for k in meta)
    # tools: tools/tool_choice/response_format kept, thinking fields dropped
    p1 = build_chat_payload(req, capabilities=["chat", "tools"])
    assert "tools" in p1 and "tool_choice" in p1 and "response_format" in p1
    assert "reasoning_effort" not in p1 and "chat_template_kwargs" not in p1
    # thinking: thinking fields kept too
    p2 = build_chat_payload(req, capabilities=["chat", "tools", "thinking"])
    assert "reasoning_effort" in p2 and "chat_template_kwargs" in p2
    # no capabilities arg = no gating (back-compat)
    p3 = build_chat_payload(req)
    assert "tools" in p3 and "reasoning_effort" in p3
    # model alias override
    p4 = build_chat_payload(req, model_name="/models/gguf/x/model.gguf")
    assert p4["model"] == "/models/gguf/x/model.gguf"


def test_model_spec_legacy_and_precedence():
    import types
    from app.providers.local.gguf import GGUFProvider
    from app.providers.local.model_spec import ModelSpec
    from app.core.error_handlers import ProviderError

    # legacy dict shape loads with defaults
    spec = ModelSpec.model_validate({"mmproj": "/x/mmproj.gguf", "chat_template_file": "/t.j", "extra_args": ["--foo"]})
    assert spec.engine == "llamacpp" and spec.capabilities == ["chat", "tools"]
    assert spec.ctx_size is None and spec.mmproj == "/x/mmproj.gguf"

    prov = GGUFProvider()
    base_cfg = prov.get_config()
    prov.get_config = lambda: base_cfg  # type: ignore[method-assign]
    gguf_cfg = types.SimpleNamespace(
        models={"m": {"ctx_size": 4096, "capabilities": ["chat"]}},
        extra_args=["--global-extra"], server_bin="", startup_timeout_s=180,
    )
    prov._gguf_cfg = lambda: gguf_cfg  # type: ignore[method-assign]

    eff = prov._effective_spec("/models/x.gguf", "m", None)
    assert eff["ctx_size"] == 4096 and eff["capabilities"] == ["chat"]
    assert eff["parallel"] == base_cfg["parallel"] and "--global-extra" in eff["extra_args"]

    req = GenerateRequest(model="m", messages=[{"role": "user", "content": "hi"}],
                          metadata={"gguf": {"ctx_size": 1024, "capabilities": ["chat", "tools"]}})
    eff2 = prov._effective_spec("/models/x.gguf", "m", req)
    assert eff2["ctx_size"] == 1024 and eff2["capabilities"] == ["chat", "tools"]

    # engine defaults < global config/env (spec unset fields inherit)
    gguf_cfg.models = {"m": {"mmproj": "/x/mmproj.gguf"}}
    eff3 = prov._effective_spec("/models/x.gguf", "m", None)
    assert eff3["ctx_size"] == base_cfg["n_ctx"] and eff3["mmproj"] == "/x/mmproj.gguf"

    # unsupported engine rejected clearly
    gguf_cfg.models = {"m": {"engine": "vllm"}}
    try:
        prov._effective_spec("/models/x.gguf", "m", None)
        assert False, "expected ProviderError"
    except ProviderError as e:
        assert "vllm" in str(e) and "llamacpp" in str(e)


def test_provider_stream_yields_thinking_and_tokens():
    from app.providers.local.gguf import GGUFProvider
    from app.providers.schemas import ModelMetadata

    class _FakeMgr:
        def __init__(self):
            self.payload = None

        async def stream_sse(self, payload):
            self.payload = payload
            yield "data: " + json.dumps({"choices": [{"delta": {"reasoning_content": "let me think"}}]})
            yield "data: " + json.dumps({"choices": [{"delta": {"content": "hello"}}]})
            yield "data: [DONE]"

        def stderr_tail(self, n=40):
            return ""

    async def scenario():
        prov = GGUFProvider()
        mgr = _FakeMgr()
        prov._manager = mgr
        prov._resolve_meta = lambda mid: _async(ModelMetadata(id=mid, name=mid, provider="gguf", path="/m/x.gguf", type="chat"))  # type: ignore[method-assign]
        prov._ensure_loaded = lambda meta, eff: _async(None)  # type: ignore[method-assign]
        prov._effective_spec = lambda path, mid, req=None: {  # type: ignore[method-assign]
            "ctx_size": 8192, "capabilities": ["chat"], "mmproj": None,
        }
        req = GenerateRequest(model="x", messages=[{"role": "user", "content": "hi"}],
                              metadata={"gguf": {"n_gpu_layers": 0}})
        events = [ev async for ev in prov.stream(req)]
        types_ = [(ev.type, ev.content) for ev in events]
        assert ("thinking", "let me think") in types_, types_
        assert ("token", "hello") in types_, types_
        assert types_[-1][0] == "complete"
        assert mgr.payload["model"] == "x.gguf"
        assert mgr.payload["messages"][0]["role"] == "user"

    _run(scenario())


async def _async(value):
    return value


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print(f"ok {t.__name__}")
    print(f"{len(tests)} tests passed")
