"""The managed ComfyUI engine, and the failure modes that made generation unusable.

Mirrors the llama.cpp runtime's shape (app/runtime/vision_runtime.py). These stub the
process rather than spawning ComfyUI — no engine, no torch, no GPU needed.
"""
import asyncio
from pathlib import Path

import pytest

from app.services import comfyui_runtime as cr


@pytest.fixture
def engine(tmp_path, monkeypatch):
    """Point the runtime at a throwaway engine directory."""
    monkeypatch.setenv("COMFYUI_DIR", str(tmp_path / "comfyui"))
    monkeypatch.setenv("COMFYUI_PORT", "8188")
    return tmp_path / "comfyui"


def _fake_main(engine: Path) -> Path:
    engine.mkdir(parents=True, exist_ok=True)
    (engine / "main.py").write_text("# comfyui")
    py = cr.venv_python()
    py.parent.mkdir(parents=True, exist_ok=True)
    py.write_text("#!/bin/sh\n")
    return py


# ── Locations ─────────────────────────────────────────────────────────────

def test_engine_lives_under_the_app_root_by_default(monkeypatch):
    """Never the user's home — ~/ComfyUI was the legacy location and is not written to."""
    monkeypatch.delenv("COMFYUI_DIR", raising=False)
    engine = cr.engine_dir()
    assert engine.name == "comfyui"
    assert "ComfyUI" not in engine.parts[-2:]  # case-sensitive: not the bare ~/ComfyUI
    assert cr.checkpoints_dir() == engine / "models" / "checkpoints"


def test_env_overrides_the_engine_dir(engine):
    assert cr.engine_dir() == engine


def test_install_route_uses_shared_gpu_detector(monkeypatch):
    monkeypatch.setattr(cr, "_hardware_route", lambda: {
        "backend": "cuda", "device": "RTX test"
    })
    assert cr._torch_args() == ""


def test_install_route_uses_cpu_wheels_for_vulkan(monkeypatch):
    monkeypatch.setattr(cr, "_hardware_route", lambda: {
        "backend": "vulkan", "device": "Vulkan test"
    })
    monkeypatch.setattr(cr.sys, "platform", "linux")
    assert "download.pytorch.org/whl/cpu" in cr._torch_args()


def _params(model: str) -> dict:
    return {"model": model, "prompt": "test", "seed": 1, "steps": 4, "cfg": 1.0,
            "width": 512, "height": 512}


def _nodes(model: str) -> dict:
    """class_type -> node for the model's graph (asserts class_types are unique enough)."""
    return {n["class_type"]: n for n in cr.build_workflow(model, _params(model)).values()}


def test_family_catalog_layout(engine):
    entry = cr.MODEL_CATALOG["qwen-image-2.1-turbo"]
    assert entry["family"] == "qwen"
    assert cr.model_missing("qwen-image-2.1-turbo")
    graph = cr.build_workflow("qwen-image-2.1-turbo", _params("qwen-image-2.1-turbo"))
    assert entry["default_steps"] == 8 and entry["default_cfg"] == 1.0
    assert {n["class_type"] for n in graph.values()} >= {"UNETLoader", "CLIPLoader", "VAELoader"}
    assert "CheckpointLoaderSimple" not in {n["class_type"] for n in graph.values()}


def test_each_family_builds_its_expected_graph(engine):
    expected = {
        "krea-2-turbo": {"UNETLoader", "CLIPLoader", "VAELoader", "KSampler", "EmptyLatentImage"},
        "flux-2-klein-4b": {"UNETLoader", "CLIPLoader", "CFGGuider", "ConditioningZeroOut",
                            "Flux2Scheduler", "EmptyFlux2LatentImage", "SamplerCustomAdvanced"},
        "hunyuan-image-2.1": {"UNETLoader", "DualCLIPLoader", "EmptyHunyuanImageLatent", "KSampler"},
        "minimax-h3-image": {"UNETLoader", "CLIPLoader", "MiniMaxH3ImageConditioning",
                             "ConditioningZeroOut", "KSampler"},
        "moss-image": {"UNETLoader", "CLIPLoader", "VAELoader", "EmptyFlux2LatentImage", "KSampler"},
    }
    clip_types = {"krea-2-turbo": "krea2", "flux-2-klein-4b": "flux2", "minimax-h3-image": "minimax",
                  "moss-image": "moss_image"}
    for model, want in expected.items():
        nodes = _nodes(model)
        assert want <= set(nodes), model
        assert cr.MODEL_CATALOG[model]["family"]
        if model in clip_types:
            assert nodes["CLIPLoader"]["inputs"]["type"] == clip_types[model]
    assert _nodes("hunyuan-image-2.1")["DualCLIPLoader"]["inputs"]["type"] == "hunyuan_image"
    assert _nodes("moss-image")["KSampler"]["inputs"]["sampler_name"] == "er_sde"
    mm = _nodes("minimax-h3-image")
    cond_id = next(k for k, v in cr.build_workflow("minimax-h3-image", _params("minimax-h3-image")).items()
                   if v["class_type"] == "MiniMaxH3ImageConditioning")
    assert mm["KSampler"]["inputs"]["positive"] == [cond_id, 0]
    assert mm["KSampler"]["inputs"]["latent_image"] == [cond_id, 1]


def test_model_missing_lists_only_its_own_files(engine):
    ids = [a["id"] for a in cr.asset_entries()]
    assert len(ids) == len(set(ids)) == 13
    for key, entry in cr.MODEL_CATALOG.items():
        missing = cr.model_missing(key)
        own = {cr.MODEL_ASSETS[aid]["filename"] for aid in entry.get("assets", [])}
        assert Path(missing[0]).name == entry["filename"]
        assert {Path(m).name for m in missing[1:]} == own
        assert len(missing) == 1 + len(entry.get("assets", []))


# ── State ─────────────────────────────────────────────────────────────────

def test_not_installed_when_main_py_is_absent(engine):
    assert cr.comfyui_runtime.installed is False


def test_installed_is_independent_of_running(engine):
    """A stopped-but-installed engine must be distinguishable from a missing one — the old
    HTTP-probe detection conflated them."""
    _fake_main(engine)
    assert cr.comfyui_runtime.installed is True
    assert cr.comfyui_runtime.running is False


def test_running_follows_the_process(engine):
    _fake_main(engine)
    runtime = cr.ComfyUIRuntime()

    class _Alive:
        def poll(self):
            return None

    class _Dead:
        def poll(self):
            return 1

    runtime._process = _Alive()
    assert runtime.running is True
    runtime._process = _Dead()
    assert runtime.running is False


def test_checkpoints_lists_only_model_files(engine):
    directory = cr.checkpoints_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "sd_xl_base_1.0.safetensors").write_text("x")
    (directory / "old.ckpt").write_text("x")
    (directory / "notes.txt").write_text("x")

    assert cr.comfyui_runtime.checkpoints() == ["old.ckpt", "sd_xl_base_1.0.safetensors"]


# ── Start ─────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_start_refuses_without_an_install(engine):
    runtime = cr.ComfyUIRuntime()
    assert await runtime.start() is False
    assert "not installed" in runtime.last_error.lower()


@pytest.mark.asyncio
async def test_start_refuses_without_a_venv(engine):
    """Cloned but never finished installing — say so instead of failing obscurely."""
    engine.mkdir(parents=True, exist_ok=True)
    (engine / "main.py").write_text("# comfyui")

    runtime = cr.ComfyUIRuntime()
    assert await runtime.start() is False
    assert "virtualenv" in runtime.last_error.lower()


@pytest.mark.asyncio
async def test_start_argv_binds_loopback_only(engine, monkeypatch):
    """ComfyUI has no authentication, and /prompt executes workflows — binding 0.0.0.0
    would expose that to the whole LAN. This is a security property, not a preference."""
    _fake_main(engine)
    captured = {}

    class _Proc:
        def __init__(self, argv, **kwargs):
            captured["argv"] = argv
            captured["cwd"] = kwargs.get("cwd")

        def poll(self):
            return None

    monkeypatch.setattr(cr.subprocess, "Popen", _Proc)

    runtime = cr.ComfyUIRuntime()

    async def _healthy():
        return True

    async def _not_already_running():
        return False

    monkeypatch.setattr(runtime, "_healthy", _healthy)
    monkeypatch.setattr(runtime, "adopt_existing", _not_already_running)

    assert await runtime.start() is True
    argv = captured["argv"]
    assert "0.0.0.0" not in argv
    assert argv[argv.index("--listen") + 1] == "127.0.0.1"
    assert "--disable-auto-launch" in argv
    assert captured["cwd"] == str(engine)
    # Runs under its own venv interpreter, never the backend's.
    assert argv[0] == str(cr.venv_python())


@pytest.mark.asyncio
async def test_start_reports_early_exit_from_the_log(engine, monkeypatch):
    """A crash on startup must surface the log tail, not a bare timeout."""
    _fake_main(engine)
    log = cr.log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("ModuleNotFoundError: No module named 'torch'\n")

    class _Dead:
        def __init__(self, *a, **k):
            pass

        def poll(self):
            return 1

    monkeypatch.setattr(cr.subprocess, "Popen", _Dead)
    runtime = cr.ComfyUIRuntime()
    assert await runtime.start() is False
    assert "torch" in runtime.last_error


# ── Model catalog ─────────────────────────────────────────────────────────

def test_catalog_filenames_match_what_the_downloader_installs():
    """The whole failure was a graph asking for one filename while the downloader produced
    another. Both read this catalogue now, so they cannot drift apart again."""
    from app.routes.comfyui import MODEL_CATALOG as route_catalog
    assert route_catalog is cr.MODEL_CATALOG

    for key, entry in cr.MODEL_CATALOG.items():
        assert entry["filename"].endswith(".safetensors")
        assert entry["url"].endswith(entry["filename"])
        assert cr.checkpoint_for(key) == entry["filename"]
    for asset in cr.MODEL_ASSETS.values():
        assert asset["filename"].endswith(".safetensors")
        assert asset["url"].endswith(asset["filename"])


def test_model_files_and_bundles_follow_comfyui_layout(engine):
    files = cr.model_files("krea-2-turbo")
    assert [f["kind"] for f in files] == ["diffusion", "text_encoder", "vae"]
    dirs = {Path(f["target_dir"]).name for f in files}
    assert dirs == {"diffusion_models", "text_encoders", "vae"}
    assert [f["filename"] for f in cr.model_files("sdxl")] == ["sd_xl_base_1.0.safetensors"]
    assert Path(cr.model_files("sdxl")[0]["target_dir"]).name == "checkpoints"

    for bundle in cr.bundle_entries():
        assert bundle["size_bytes"] == sum(f["size_bytes"] for f in bundle["files"])
        assert bundle["installed"] is False and bundle["missing_bytes"] == bundle["size_bytes"]

    # Existing file (and a partial .part) shrink what is left to download.
    entry = cr.MODEL_CATALOG["krea-2-turbo"]
    cr.models_dir("vae").mkdir(parents=True, exist_ok=True)
    vae = next(a for a in cr.asset_entries() if a["id"] == "krea2-vae")
    (cr.models_dir("vae") / vae["filename"]).write_text("x")
    cr.models_dir("diffusion").mkdir(parents=True, exist_ok=True)
    (cr.models_dir("diffusion") / f"{entry['filename']}.part").write_bytes(b"0" * 1000)
    krea = next(b for b in cr.bundle_entries() if b["id"] == "krea-2-turbo")
    assert krea["missing_bytes"] == krea["size_bytes"] - vae["size_bytes"] - 1000
    assert [f["installed"] for f in krea["files"]] == [False, False, True]


def test_available_models_only_includes_installed_checkpoints_or_complete_families(engine):
    (cr.checkpoints_dir()).mkdir(parents=True, exist_ok=True)
    (cr.checkpoints_dir() / "majicmixRealistic_v7.safetensors").write_text("x")
    assert cr.available_models() == ["majicmixRealistic_v7.safetensors"]

    # A diffusion model only becomes available once its diffusion file AND all assets exist.
    entry = cr.MODEL_CATALOG["minimax-h3-image"]
    cr.models_dir("diffusion").mkdir(parents=True, exist_ok=True)
    (cr.models_dir("diffusion") / entry["filename"]).write_text("x")
    assert "minimax-h3-image" not in cr.available_models()
    for asset in cr.asset_entries():
        if asset["id"] in entry["assets"]:
            cr.models_dir(asset["kind"]).mkdir(parents=True, exist_ok=True)
            (cr.models_dir(asset["kind"]) / asset["filename"]).write_text("x")
    assert "minimax-h3-image" in cr.available_models()


def test_repo_ref_supports_minimax_h3():
    assert cr.REPO_REF == "v0.49.3"


def test_checkpoint_for_is_case_insensitive_and_rejects_unknown():
    assert cr.checkpoint_for("SDXL") == "sd_xl_base_1.0.safetensors"
    assert cr.checkpoint_for("flux-dev") is None
    assert cr.checkpoint_for("") is None


def test_image_request_parameters_reach_all_local_workflows():
    params = {"prompt": "test", "steps": 13, "seed": 123, "cfg": 7,
              "width": 512, "height": 768}
    for model, sampler_id in (("sdxl", "3"), ("sd15", "3"), ("qwen-image-2.1-turbo", "7"),
                              ("krea-2-turbo", "7"), ("hunyuan-image-2.1", "7"),
                              ("minimax-h3-image", "6"), ("moss-image", "7")):
        sampler = cr.build_workflow(model, params)[sampler_id]["inputs"]
        assert sampler["steps"] == 13 and sampler["seed"] == 123, model
    flux = cr.build_workflow("flux-2-klein-4b", params)
    assert flux["9"]["inputs"]["steps"] == 13 and flux["7"]["inputs"]["noise_seed"] == 123


# ── Generation-path helpers ───────────────────────────────────────────────

def test_history_error_extracts_the_failure():
    """A failed run has no outputs; polling only for outputs reported it as a timeout."""
    from app.services.local_image import _history_error

    entry = {"status": {"status_str": "error", "messages": [
        ["execution_start", {}],
        ["execution_error", {"node_type": "CheckpointLoaderSimple",
                             "exception_message": "value not in list"}],
    ]}}
    msg = _history_error(entry)
    assert msg and "value not in list" in msg and "CheckpointLoaderSimple" in msg


def test_history_error_is_none_for_success_and_pending():
    from app.services.local_image import _history_error

    assert _history_error({"status": {"status_str": "success"}}) is None
    assert _history_error({}) is None
    assert _history_error({"status": {"status_str": "error"}}) is not None


def test_node_errors_names_the_offending_node():
    from app.services.local_image import _node_errors

    body = {"node_errors": {"4": {"errors": [{
        "type": "value_not_in_list",
        "message": "Value not in list",
        "extra_info": {"received_value": "sdxl.safetensors"},
    }]}}}
    out = _node_errors(body)
    assert "node 4" in out and "sdxl.safetensors" in out


class _FakeResp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status = status

    async def json(self, content_type=None):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _FakeSession:
    """Serves a canned /models/checkpoints list."""

    def __init__(self, checkpoints=None, status=200):
        self._checkpoints = checkpoints or []
        self._status = status

    def get(self, url):
        return _FakeResp(self._checkpoints, self._status)


@pytest.mark.asyncio
async def test_resolve_checkpoint_matches_the_installed_file(engine):
    from app.services.local_image import _resolve_checkpoint

    session = _FakeSession(["sd_xl_base_1.0.safetensors"])
    name, err = await _resolve_checkpoint(session, "sdxl")
    assert name == "sd_xl_base_1.0.safetensors" and err is None


@pytest.mark.asyncio
async def test_resolve_checkpoint_accepts_an_installed_custom_filename(engine):
    from app.services.local_image import _resolve_checkpoint

    name, err = await _resolve_checkpoint(
        _FakeSession(["majicmixRealistic_v7.safetensors"]),
        "majicmixRealistic_v7.safetensors",
    )
    assert name == "majicmixRealistic_v7.safetensors" and err is None


@pytest.mark.asyncio
async def test_resolve_checkpoint_reports_the_missing_file(engine):
    """The negative case that matters: a model with no checkpoint must fail *before*
    reaching /prompt, naming the file, instead of hanging 120s on a ComfyUI timeout."""
    from app.services.local_image import _resolve_checkpoint

    session = _FakeSession(["something_else.safetensors"])
    name, err = await _resolve_checkpoint(session, "sdxl")
    assert name is None
    assert "sd_xl_base_1.0.safetensors" in err
    assert "something_else.safetensors" in err


@pytest.mark.asyncio
async def test_resolve_checkpoint_rejects_an_unknown_model(engine):
    from app.services.local_image import _resolve_checkpoint

    name, err = await _resolve_checkpoint(_FakeSession([]), "flux-dev")
    assert name is None
    assert "Unknown image model" in err


@pytest.mark.asyncio
async def test_resolve_checkpoint_falls_back_to_disk_when_server_is_down(engine):
    """While ComfyUI is stopped there is no /models/checkpoints to ask, but the managed
    directory is ours to read — so the error can still name the real file."""
    from app.services.local_image import _resolve_checkpoint

    directory = cr.checkpoints_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "sd_xl_base_1.0.safetensors").write_text("x")

    name, err = await _resolve_checkpoint(_FakeSession([], status=503), "sdxl")
    assert name == "sd_xl_base_1.0.safetensors" and err is None
