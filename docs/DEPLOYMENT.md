---
title: Deployment
description: Deploy LM-WebUI with the native service manager, or as a Docker container.
section: Operate
order: 4
---

# Deployment

LM-WebUI runs as a native application managed by a service, with hardware-specific runtimes (MLX, ComfyUI) connected through the admin Runtime Manager. A Docker image is also available as an alternative for containerized environments.

```text
LM-WebUI service → runtime connector → host runtime
```

## Recommended native installation

Requirements:

- Python 3.10+
- Node.js (for building the frontend)
- git

Run the installer:

```bash
curl -fsSL https://raw.githubusercontent.com/lm-webui/lm-webui/main/install.sh | bash
```

This installs the application to `~/.lmwebui/` (configurable via `LMWEBUI_HOME`):

- Application code under `app/` and `web/`
- Data under `data/`
- Models under `models/`
- Logs under `logs/`

It registers a `systemd` service (Linux) or `launchd` service (macOS), installs an `lm-webui` CLI (`start|stop|restart|status|logs|update`), and starts the app on `http://localhost:7070`.

Check readiness with:

```bash
lm-webui status
curl http://localhost:7070/api/health
```

The app serves both the frontend and API. It does not install host drivers or host runtimes.

## Docker (alternative)

For containerized deployments, a Docker image bundles the application in one container:

```bash
git clone https://github.com/lm-webui/lm-webui.git
cd lm-webui
docker compose up -d --build
```

Open `http://localhost:7070`. Check readiness with:

```bash
curl http://localhost:7070/api/health
docker compose ps
```

The container serves both the frontend and API. It does not install host drivers or host runtimes.

## Persistence

Native install keeps data on the host under `~/.lmwebui/`. Docker bind-mounts the same directories
from the repository checkout into the container (`docker-compose.yml`):

| Data | Native | Docker |
| --- | --- | --- |
| SQLite/application data | `~/.lmwebui/data` | `./.lmwebui/data` → `/backend/data` |
| Generated media/uploads | `~/.lmwebui/media` | `./.lmwebui/media` → `/backend/media` |
| Local models | `~/.lmwebui/models` | `./.lmwebui/models` → `/backend/models` |
| Secrets | `~/.lmwebui/.secrets` | `./.lmwebui/secrets` → `/backend/.secrets` |

Back up the data and models before upgrades. Never commit `.env`, `.secrets`, API keys, databases, or model files.

## GGUF engine tuning

GGUF (llama.cpp) is bundled with hardware-aware defaults. Override via environment variables on the `lm-webui` service in `docker-compose.yml` (Docker) or in the native service environment:

| Variable | Default | Description |
|----------|---------|-------------|
| `GGUF_N_CTX` | 8192 | Context window (docker-compose sets 4096) |
| `GGUF_N_GPU_LAYERS` | hardware auto-detect (fallback -1) | GPU layers (-1=all, 0=CPU) |
| `GGUF_FLASH_ATTN` | hardware auto-detect (fallback 1) | Flash attention (1=on, 0=off) |
| `GGUF_CACHE_TYPE_K` | q8_0 | Key cache (f16, q8_0, q4_0) |
| `GGUF_CACHE_TYPE_V` | q8_0 | Value cache (f16, q8_0, q4_0) |
| `GGUF_N_THREADS` | hardware auto-detect (fallback 0) | CPU threads (0=auto) |
| `GGUF_USE_MMAP` | hardware auto-detect (fallback 1) | Memory-map model weights |
| `GGUF_USE_MLOCK` | hardware auto-detect (fallback 0) | Lock model in RAM |
| `GGUF_PARALLEL` | 1 | Parallel request slots |
| `GGUF_JINJA` | 1 | Use the model's Jinja chat template |

Context window, GPU toggle, and KV cache quality are also adjustable from the Runtime Manager UI (Settings → Runtime Manager); the slider range is 1024–131072. Env vars serve as system defaults; UI changes apply per-session.

### Retrieval (RAG)

Retrieval models (granite embedder, FlashRank reranker, SigLIP2 text/vision) are prewarmed at startup: granite and FlashRank are loaded, RapidOCR is bundled, and SigLIP2 files are downloaded without loading ONNX sessions. Set `LMWEBUI_RAG_PREWARM=0` to skip prewarm. Models cache under `<data_dir>/cache/{fastembed,flashrank,siglip2}` — that is `~/.lmwebui/data/cache` natively and `/backend/data/cache` in Docker, so it lives inside the mounted data volume and survives rebuilds. Offline installs fall back to granite text search when SigLIP2 can't be downloaded. See [Multimodal RAG](./multimodal-rag.md).

### Vision (llama-server)

Vision models are served by `llama-server`. The installer (`install.sh`) installs it as part of the GGUF
runtime and adds it to the service `PATH`; the bundled Docker image includes the same pinned binary. Only
custom images or manual deployments need to put `llama-server` on the backend service `PATH` (or set
`LLAMA_SERVER_BIN`), otherwise Vision reports not-ready. Vision bundles live in `models/vision/<model>/`
and consist of a main GGUF plus its `mmproj`.

`CORS_ORIGINS` is a comma-separated allowlist of browser origins (defaults to `http://localhost:5177,
http://localhost:7070`). Browsers reject `*` together with credentials, so add your deployed origin here.

## External runtimes

### Docker host bridge

Docker cannot safely run host CLIs or access host hardware directly. Install the host helper on
the native machine and keep it bound to loopback:

```bash
export LMWEBUI_HOST_AGENT_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
lm-webui-host runtime serve --host 127.0.0.1 --port 8765
```

Set these variables for the web container:

```bash
LMWEBUI_HOST_AGENT_URL=http://host.docker.internal:8765
LMWEBUI_HOST_AGENT_TOKEN=<same-token>
```

The bridge requires the bearer token and exposes only explicitly supported host operations. Keep it
on loopback unless a separately authenticated private network is required.

**The bridge covers external inference runtimes only — not the Agent Hub.** Agent install, config
editing, chat and the interactive terminal all run where the *backend* runs. In Docker that is the
container, so the app will report an agent as not installed unless its CLI is installed inside the
container, and the install button has no terminal to open (it returns 409 and shows the command to
copy instead). To reuse host credentials from the container, uncomment the four `~/.claude`,
`~/.codex`, `~/.config/opencode` and `~/.hermes` mounts in `docker-compose.yml` — they expose your
real credentials to the container, so they are opt-in on purpose.

Install host dependencies for hardware-accelerated local inference. MLX is loaded in-process by the backend; ComfyUI remains an external service.

**MLX** (Apple Silicon macOS only):
```bash
pip install mlx mlx-lm mlx-optiq
```

**ComfyUI** (any platform):
```bash
git clone https://github.com/comfyanonymous/ComfyUI
cd ComfyUI && pip install -r requirements.txt
python main.py --port 8188 --listen 0.0.0.0
```

**Ollama / vLLM** — configured as API providers in Settings → API Providers. No Runtime Manager integration needed. Enter the endpoint URL, test, and save.

The Runtime Manager auto-detects running external services via HTTP probes on `localhost` (native install) or `host.docker.internal` (Docker). No host agent, no Docker socket needed for detection. Only *installing* a runtime goes through the host bridge (see above), and only from Docker.

## Office deployment

For a small office or SMB deployment:

1. Run LM-WebUI on a trusted internal server (native install or Docker).
2. GGUF (llama.cpp engine) inference is available immediately — bundled with hardware-accelerated defaults.
3. For additional engines and runtimes:
   - Install the MLX framework on a macOS workstation, or Ollama/vLLM/ComfyUI on any host machine.
   - The Runtime Manager auto-detects running services via `localhost` (native) or `host.docker.internal` (Docker) probes.
   - Connect with one click from the admin Runtime Manager UI.
4. Configure API providers (OpenAI, Anthropic, Google, Ollama, vLLM) in Settings → API Providers.
5. Create users through the admin user-management menu.

> **Runtime Manager scope**: Manages inference engines and formats — llama.cpp (GGUF engine config), MLX (engine on Apple Silicon), and ComfyUI (image workflow runtime). Ollama and vLLM are configured as API providers, not managed runtimes.

Normal users cannot install runtimes, change endpoints, or control host services.

## Operations

Native install:

```bash
lm-webui start
lm-webui stop
lm-webui restart
lm-webui status
lm-webui logs
lm-webui update
```

Docker:

```bash
docker compose logs -f
docker compose restart
docker compose down
docker compose up -d --build
```

GPU drivers and kernel components must be installed through the host operating system. LM-WebUI does not install them automatically.

See [CLI reference](./cli.md), [Architecture](./architecture.md), and [Security](../SECURITY.md).
