# LM WebUI 🛡️

LM-WebUI is the local-first control plane for AI workloads.

Run and operate models, inference runtimes, agents, tools, retrieval, and
usage from one workspace across local and cloud environments.

![lm-webui](assets/lm-webui-header.png)

<p align="center">
  <a href="https://github.com/lm-webui/lm-webui/releases">
    <img alt="Latest release" src="https://img.shields.io/github/v/release/lm-webui/lm-webui?style=for-the-badge&color=blue" />
  </a>
  <a href="LICENSE">
    <img alt="MIT license" src="https://img.shields.io/badge/license-MIT-black?style=for-the-badge" />
  </a>
  <a href="https://lmwebui.com">
    <img alt="Website" src="https://img.shields.io/badge/Website-lmwebui.com-orange?style=for-the-badge" />
  </a>
  <a href="./docs/">
    <img alt="Documentation" src="https://img.shields.io/badge/Docs-read-lightgrey?style=for-the-badge" />
  </a>
  <br/>
  <img alt="13+ model providers" src="https://img.shields.io/badge/providers-13+-blueviolet?style=for-the-badge" />
  <img alt="Runs offline" src="https://img.shields.io/badge/local--first-runs%20offline-green?style=for-the-badge" />
</p>

<p align="center">
  <b>Run Local AI, Without the Complexity</b><br/>
  <sub>LLMs, vision, image generation, RAG and CLI agents in one self-hosted workspace —
  on your machine or your cloud keys.</sub>
</p>

## The problem

Setting up local AI today usually means:

- Installing (and troubleshooting) several runtimes by hand — llama.cpp, MLX, ComfyUI — each with its own CLI and config.
- Downloads that are secretly 3–4 files across 3 folders: a diffusion model + text encoder + VAE, or a GGUF model + an `mmproj` projector that must match it.
- Vision that silently doesn't work because the right `mmproj` wasn't found beside the model.
- Switching between local models and cloud APIs inside every chat by hand.

AI workloads are assembled from separate models, runtimes, agents, tools,
retrieval systems, and provider dashboards. That makes execution difficult to
configure, monitor, debug, and control.

LM-WebUI brings that execution layer together in one workspace while preserving
local-first deployment and hybrid cloud flexibility.

### What LM-WebUI controls

- Models and model providers (local and cloud, including custom OpenAI-compatible endpoints)
- Local inference runtimes (llama.cpp / GGUF, MLX, ComfyUI)
- Image-generation models and their multi-file workflow bundles
- Agent sessions and host CLI agents (Claude Code, Codex, OpenCode, Hermes)
- Multimodal retrieval and context
- Modality-aware execution routing
- Usage and token tracking
- Hardware-aware execution
- Generated artifacts and media

LM-WebUI combines runtime management, multimodal chat, retrieval, image generation, and agent workflows in one privacy-first workspace.

---

<p align="center">
  <img src="./assets/demo.png" width="1080" />
</p>

<p align="center">
  <img alt="GGUF + MLX native" src="https://img.shields.io/badge/%F0%9F%A6%99-GGUF%20%2B%20MLX%20native-8B5CF6?style=for-the-badge" />
  <img alt="8 image models, 1-click bundles" src="https://img.shields.io/badge/%F0%9F%8E%A8-8%20image%20models%2C%201--click%20bundles-E11D48?style=for-the-badge" />
  <img alt="13+ providers" src="https://img.shields.io/badge/%F0%9F%94%8C-13%2B%20providers-0284C7?style=for-the-badge" />
  <br/>
  <img alt="Smart-Modality routing" src="https://img.shields.io/badge/%F0%9F%A7%A0-Smart--Modality%20routing-F59E0B?style=for-the-badge" />
  <img alt="100% local, zero telemetry" src="https://img.shields.io/badge/%F0%9F%94%92-100%25%20local%20%C2%B7%20zero%20telemetry-16A34A?style=for-the-badge" />
</p>

No more setup maze. **LM-WebUI makes local AI inference easier to run and use.** Install and manage inference runtimes, download models, and work with local AI instantly from one interface.

Powered by **Smart-Modality™**, an intent-routing system that automatically determines what each request needs, chat, files, RAG, web search, vision, or image generation. No manual model switching, no unnecessary processing, and reducing unnecessary context to achieve more efficient inference especially on low resource hardware. Make your local AI workflow multimodal without making it more complicated.

Run locally when you want, connect cloud APIs when you need, and keep control of your data.

Built open-source for developers, system integrators, and organizations that want **easy local inference, reproducibility, and infrastructure-level control** without the usual setup overhead.

---

## 🚀 Quick Start

### One-Line Install (Recommended)

Install LM-WebUI with one command:

```bash
curl -fsSL https://lmwebui.com/install.sh | bash
```

The installer sets up LM-WebUI as a system service and starts it automatically.

Open `http://localhost:7070` in your browser.

Your models, data, and configuration are stored locally under ~/.lmwebui/. You can change the location with the LMWEBUI_HOME environment variable.

---

## ⚡ Core Features

| Feature | Capabilities |
|---|---|
| **Smart-Modality™** | Automatically chooses the right path for each request: direct chat, RAG, web search, vision, or image generation. Simple tasks stay fast, retrieval runs only when needed, and live web search is handled as a text retrieval path. |
| **Runtime Manager** | Manages the inference engines and model formats below — llama.cpp (GGUF), MLX, and ComfyUI (image workflows). Multi-file models (GGUF + `mmproj`, diffusion + encoders + VAE) download as **one bundled task** into the right folders, with per-file retry, `.part` resume, aggregate progress, and cancel — progress survives closing the UI. Ollama and vLLM are configured as API providers in Settings. |
| **Files & RAG** | Upload documents, images, and audio for conversation context. Extract/OCR content, upload status, file references, and citation display. Retrieval via **LatentFusion RAG** that makes a single query finds relevant text chunks and visually-matching images and shared latent vector space, fused with Reciprocal Rank Fusion. |
| **Multimodal Retrieval** | Cross-modal search across docs, images, and audio in one latent index (SigLIP2 text + vision, CLAP-ready). A text query returns matching paragraphs and diagrams/charts in a single pass. |
| **Multimodal Vision** | Analyze images, screenshots, diagrams, and other visual content using compatible local vision models — auto-routed, no manual model switching. Simple image questions answer directly via the vision model; complex ones compose with RAG and web context.
| **Chat** | Chat with local or cloud AI models from one interface. Supports GGUF/llama.cpp, MLX, Ollama, vLLM, OpenAI, Gemini, Anthropic, DeepSeek, Grok, OpenRouter, Strata, and **custom OpenAI-compatible endpoints** (any base URL + model). Includes streaming, code rendering, Mermaid diagrams, tables, conversations, and web search. |
| **Image Generation** | Dedicated Image Studio with prompt, size, quality, and seed controls. Gallery for browsing and reuse. Supports OpenAI, Google Gemini, and local ComfyUI with **8 curated Comfy-Org model bundles one click away** — Qwen Image 2.1, Krea 2, Flux 2 Klein 4B, Hunyuan Image 2.1, MiniMax H3 Image, MOSS Image, SDXL, and SD 1.5 — each showing its total download size up front. |
| **Projects** | Group related conversations with reusable custom system prompts. Ideal for recurring workflows like code review, research, or team-specific assistant configurations. |
| **Agent Hub** | Chat with host CLI agents — Claude Code, Codex, OpenCode, Hermes — in multi-turn, resumable sessions. Reopen any past session from the rail to continue it, and manage each agent's config/skill/memory. Backed by the installed CLI, not a wrapper. |
| **Voice & Video** | Transcribe voice notes and audio (ASR → text into the retrieval index) and summarize linked YouTube videos — queried just like documents. |
| **Hardware Detection** | Automatic detection of CPU, CUDA, ROCm, and Apple Metal with dynamic memory and layer optimization for efficient local execution. |
| **GGUF / llama.cpp** | Built-in GGUF model lifecycle, download from HuggingFace, upload, validate, and serve models locally via the llama.cpp engine. Unified model bundles for text and multimodal: the resolver auto-pairs a model with its `mmproj` projector even when the projector's quant differs (e.g. a Q4_K_M model with a BF16-only projector), tagged with `text` / `vision` capability chips. Background, single-flight queue with 3-attempt retry, `.part` resume, and aggregate progress that survives closing the UI. |
| **MLX** | Inference on Apple Silicon via the MLX framework (`mlx-lm`). Model download from HuggingFace with one click. Seamless chat integration. |
| **Artifacts** | Persistent structured document storage with versioning, project and conversation association, and soft-delete support. |
| **Usage Analytics** | Token and request tracking per provider and model. Admin dashboard with usage summaries, per-user breakdowns, and CSV export. |
| **Self-Hosted Ready** | Native Python service, zero external telemetry, offline-capable. Data in `~/.lmwebui/`. Docker deployment also available. |

---

##  MLX

- **Apple Silicon Optimized**: Native MLX inference (`mlx-lm`) without an additional model server
- **One-Click Setup**: Install and manage MLX from the Runtime Manager
- **Model Management**: Download, organize, or remove MLX models with one click
- **HuggingFace Integration**: Direct download support from HuggingFace MLX repositories
- **Seamless Integration**: Use MLX models directly in the chat interface
- **Automatic Detection**: Auto-detects Apple Silicon hardware and manages the MLX framework

---

## 🤗 GGUF / llama.cpp

- **Model Management**: One card per model — main GGUF plus any companion files (`mmproj`), downloaded as one resumable bundle into its own folder
- **Vision Models**: Image-text-to-text (VL) GGUF models auto-pair with their `mmproj` even when its quant differs from the main model, with `text` / `vision` capability chips shown before you download
- **HuggingFace Integration**: Direct download from HuggingFace repositories with auto-resolved quantization options and total bundle size shown up front
- **Hardware Awareness**: Detects available hardware and helps you choose a compatible engine and model
- **Seamless Integration**: Use GGUF models directly in the chat interface

---

## 📖 Documentation

For detailed documentation, see the [`docs/`](./docs/) directory:

- **[Getting Started](./docs/getting-started.md)** — Complete setup guide
- **[Features](./docs/features.md)** — Detailed feature documentation
- **[Architecture](./docs/architecture.md)** — Backend, frontend, provider, and runtime design
- **[Deployment](./docs/DEPLOYMENT.md)** — Production deployment guides
- **[CLI](./docs/cli.md)** — Host CLI reference
- **[Troubleshooting](./docs/troubleshooting.md)** — Common issues and how to fix them
- **[API Reference](./docs/api-reference.md)** — HTTP endpoints and payloads
- **[Contributing](./CONTRIBUTING.md)** — How to contribute to the project
- **[Security](./SECURITY.md)** — Security policy and practices

---

## </> Architecture

LM-WebUI is a **React + FastAPI** application, a modular monolith backend and a feature-based frontend, orchestrated by a Smart-Modality router that routes each request to the right capability.

See **[docs/architecture.md](./docs/architecture.md)** for the full directory structure, module breakdown, data flows, and design decisions.

---

## 🔧 Development Setup

For contributors and developers who want to run LM-WebUI from source:

```bash
git clone https://github.com/lm-webui/lm-webui.git
cd lm-webui

# Start backend
cd backend
uv venv .venv && source .venv/bin/activate && uv pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 7070

# In another terminal, start frontend
cd web
npm install
npm run dev
```

The development frontend runs on the configured Vite port and proxies API requests to the backend on port 7070.

---

## 🚢 Deployment

### Native One-line Install

The `install.sh` script sets up a systemd (Linux) or launchd (macOS) service running on port 7070.

```bash
curl -fsSL https://raw.githubusercontent.com/lm-webui/lm-webui/main/install.sh | bash
```

Data, models, and config live in `~/.lmwebui/` (override with `LMWEBUI_HOME` environment variable).

### Docker (alternative)

For containerized server deployments, Docker Compose is available in the repository:

```bash
git clone https://github.com/lm-webui/lm-webui.git
cd lm-webui
docker compose up --build
```

Open `http://localhost:7070`.

### Persistence

| Data | Location |
|---|---|
| SQLite / application data | `./.lmwebui/data` → `/backend/data` |
| Generated media / uploads | `./.lmwebui/media` → `/backend/media` |
| Local models | `./.lmwebui/models` → `/backend/models` |
| Secrets | `./.lmwebui/secrets` → `/backend/.secrets` |

See [Host CLI](./docs/cli.md) and [Deployment](./docs/DEPLOYMENT.md) for setup, runtime endpoints, and troubleshooting.

---

## 🤝 Contributing

We welcome and appreciate all kinds of contributions!

Please see our [Contributing Guide](./CONTRIBUTING.md) for details.

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Add or update tests where appropriate
5. Submit a pull request

Not ready to code? Bug reports, feature ideas, documentation improvements, and real-world testing are also valuable contributions. 🙏

---

## 📄 License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.

---

## Star History

<a href="https://www.star-history.com/?repos=lm-webui%2Flm-webui&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=lm-webui/lm-webui&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=lm-webui/lm-webui&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=lm-webui/lm-webui&type=date&legend=top-left" />
 </picture>
</a>

---

## 🔗 Links

- **Website**: [lmwebui.com](https://lmwebui.com)
- **GitHub**: [github.com/lm-webui/lm-webui](https://github.com/lm-webui/lm-webui)
- **Issues**: [GitHub Issues](https://github.com/lm-webui/lm-webui/issues)
- **Discussions**: [GitHub Discussions](https://github.com/lm-webui/lm-webui/discussions)

---

## 🙏 Acknowledgments
   
LM-WebUI is a thin layer standing on a very tall AI stack. None of this would exist without the
people who built the foundations, shout-out to [llama.cpp](https://github.com/ggml-org/llama.cpp), [MLX](https://github.com/ml-explore/mlx), [huggingface](https://huggingface.co), [ComfyUI](https://github.com/comfy-org/comfyui), and other foundational open source library that make LM-WebUI posible.  

---

<p align="center">
  <b>Let's shape the future of local AI together 🤜🤛</b>
</p>
