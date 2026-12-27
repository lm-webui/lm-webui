---
title: Getting Started
description: Install LM-WebUI and start your first conversation.
section: Start here
order: 1
---

# Getting Started

Welcome to LM WebUI! This guide will help you get up and running quickly.

## Quick Start Options

### Option 1: One-Line Installation (Recommended)

```bash
curl -fsSL https://lmwebui.com/install.sh | bash
```

This will:

- Check for Python 3.10+ (installs `uv` if available to manage Python)
- Download the latest release tarball to `~/.lmwebui/` (the frontend ships prebuilt, so Node.js isn't needed)
- Install Python dependencies
- Install a pinned `llama-server` binary for GGUF chat and Vision
- Install systemd (Linux) or launchd (macOS) service
- Start the service on port 7070

Access the application at `http://localhost:7070`

### Option 2: Manual Installation (For Developers)

```bash
# 1. Clone the repository
git clone https://github.com/lm-webui/lm-webui.git
cd lm-webui

# 2. Backend setup
cd backend
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
pip install -r requirements.txt

# 3. Frontend setup
cd ../web
npm install

# 4. Start services
# Terminal 1: Backend
cd backend && uvicorn app.main:app --host 0.0.0.0 --port 7070 --reload

# Terminal 2: Frontend
cd web && npm run dev

# Access at http://localhost:5177
```

### Option 3: Docker (For Server Deployment)

For containerized server environments, deploy with Docker instead. See the [Deployment guide](./DEPLOYMENT.md) for the Docker setup and production configuration.

## First Steps

### 1. Create an Account

1. Open the app in your browser — `http://localhost:7070` for the one-line install, or `http://localhost:5177` for the manual development setup
2. Click "Register" to create a new account
3. Enter your email and password
4. You'll be automatically logged in after registration

### 2. Configure API Keys (Optional)

If you want to use cloud-based AI models:

1. Go to Settings (gear icon in sidebar)
2. Navigate to "API Keys" section
3. Add your OpenAI, Anthropic, or other API keys
4. Keys are encrypted before storage

### 3. Start Chatting

1. Type your first message in the chat input
2. Select a model from the dropdown:
   - **Local models**: GGUF models you've downloaded
   - **Cloud models**: OpenAI, Anthropic, etc. (requires API keys)
   - **Ollama**: Local Ollama models if installed
3. Click send or press Enter

### 4. Try Advanced Features

- **Upload files**: Drag and drop images or documents
- **Search mode**: Toggle web search from the composer's tools menu
- **Image mode**: Switch the composer to image generation
- **Coding mode**: Enable a programming-oriented assistant for code prompts
- **Use RAG**: Just attach a document or image and ask about it — retrieval kicks in automatically when the question needs your files
- **Download GGUF models**: Go to Runtime Manager → GGUF to download local models

## Basic Configuration

### Environment Variables

Create a `.env` file in the project root or set these on the `lm-webui` service in `docker-compose.yml`:

```bash
# Frontend (.env in project root)
VITE_BACKEND_URL=http://localhost:7070

# Backend (backend/.env)
BACKEND_HOST=0.0.0.0
BACKEND_PORT=7070
DATABASE_URL=sqlite:///./data/app.db
SECRET_KEY=your-secret-key-here
CORS_ORIGINS=http://localhost:5177,http://localhost:7070
```

`CORS_ORIGINS` is a comma-separated list of allowed origins (browsers reject `*` together with credentials).
It defaults to `http://localhost:5177,http://localhost:7070`; add your deployed origin there.

**GGUF engine tuning** — set these on the `lm-webui` service in `docker-compose.yml` to override hardware-auto-detected defaults:

```yaml
environment:
  - GGUF_N_CTX=8192          # Context window (default 8192; Docker compose pins 4096)
  - GGUF_N_GPU_LAYERS=-1     # GPU layers: -1=all, 0=CPU, N=first N layers (default: hardware auto-detect)
  - GGUF_FLASH_ATTN=1        # Flash attention: 1=on (faster), 0=off (default: hardware auto-detect)
  - GGUF_CACHE_TYPE_K=q8_0   # Key cache: f16, q8_0, q4_0
  - GGUF_CACHE_TYPE_V=q8_0   # Value cache: f16, q8_0, q4_0
  - GGUF_N_THREADS=0         # CPU threads: 0=auto (default: hardware auto-detect)
  - LMWEBUI_LOCAL_MAX_ACTIVE=1 # Maximum concurrent local generations
  - LMWEBUI_LOCAL_MAX_QUEUE=8  # Maximum queued local generations
  - LMWEBUI_RAG_PREWARM=0      # Skip loading/downloading retrieval models at startup
```

> A subset of these (context window, GPU toggle, KV cache quality) are also adjustable from the Runtime Manager UI. Env vars serve as backend defaults. Applying local runtime changes unloads the resident model before the next generation uses the new settings.

### Configuration File

The installer writes `~/.lmwebui/config.yaml` (override the location with `LMWEBUI_HOME`). It holds the main backend sections: `paths`, `rag`, `vision`, and `gguf` (including per-model overrides). The bind address and port are not read from `config.yaml` — they come from the service definition (systemd unit / launchd plist); see the CLI docs if you need to change the port.

## Common Tasks

### Download a GGUF Model

1. Go to Runtime Manager → GGUF, then click "Download text model" (or "Download vision model").
2. Enter a HuggingFace repo ID (or a direct `.gguf` URL) and Resolve.
3. For a **vision model**, select a main model **and** one `mmproj`, then download the pair.
4. Downloads run in a **single-flight queue in the background** — they continue even if you close the dialog, and progress resyncs when you reopen it. Only one download runs at a time; others wait in the queue.
5. Once downloaded, the model appears in the Runtime Manager model list and chat model selection.

### Use Vision (image understanding)

1. Download a vision (VL) model and its `mmproj` (they are stored together in `models/vision/<model>/`).
2. Confirm `llama-server` is available — it is installed as part of the GGUF runtime.
3. In Runtime Manager → GGUF, the **Vision** capability shows **Ready** once a complete bundle is present.
4. Attach an image in the composer; the Smart-Modality pipeline routes it to the vision capability.

### Upload Files for Context

1. Drag and drop files into the chat area
2. Supported formats:
   - **Images**: PNG, JPG, WebP — text extracted with OCR (RapidOCR, bundled with the app; no model download)
   - **Documents**: PDF (scanned PDFs fall back to OCR), DOCX, spreadsheets (XLSX/XLS), plain text/Markdown
   - **Audio**: MP3, WAV, M4A, FLAC, OGG, AAC — transcribed when an ASR provider is enabled
3. Files are automatically added to conversation context

### Streaming and cancellation

Responses stream into the chat as they're generated. While a response is being generated you can stop it from the composer. You can also toggle Search, Image, and Coding modes from the composer's tools menu to change how a message is handled.

## Troubleshooting Common Issues

### "Backend not responding"

```bash
# Check if backend is running
curl http://localhost:7070/health

# If not, start it:
cd backend && uvicorn app.main:app --host 0.0.0.0 --port 7070 --reload
```

### "Frontend not loading"

```bash
# Check if frontend dev server is running
curl http://localhost:5177

# If not, start it:
cd web && npm run dev
```

### "Database errors"

```bash
# Delete and recreate database (native install)
rm -f ~/.lmwebui/data/sql_db/app.db
lm-webui restart
```

### "Port already in use"

```bash
# Find and kill process using port 7070 or 5177
lsof -ti:7070 | xargs kill -9
lsof -ti:5177 | xargs kill -9
```

## Next Steps

- Read the [Features](./features.md) documentation to learn about all capabilities
- Check the [API Reference](./api-reference.md) for integration options
- See [Deployment](./DEPLOYMENT.md) for production setup
- Review [Contributing](../CONTRIBUTING.md) if you want to help improve LM WebUI

## Need Help?

- Check the [Troubleshooting](./troubleshooting.md) guide
- Join [GitHub Discussions](https://github.com/lm-webui/lm-webui/discussions)
- Open an [Issue](https://github.com/lm-webui/lm-webui/issues) for bugs
