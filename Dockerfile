# --- Stage 1: Build Frontend ---
FROM node:24-alpine AS frontend-builder
WORKDIR /frontend
RUN chown node:node /frontend
COPY --chown=node:node package.json /package.json
COPY --chown=node:node scripts /scripts
COPY --chown=node:node web/package*.json ./
USER node
RUN npm ci
COPY --chown=node:node web/ ./
RUN npm run build

# --- Stage 2: Runtime ---
FROM python:3.12-slim-bookworm
WORKDIR /backend

RUN apt-get update && apt-get install -y \
    libgomp1 libstdc++6 curl git build-essential cmake \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PIP_ROOT_USER_ACTION=ignore \
    PIP_NO_CACHE_DIR=1 \
    PIP_BREAK_SYSTEM_PACKAGES=1 \
    APP_PATHS_DATA_DIR=/backend/data \
    APP_PATHS_MEDIA_DIR=/backend/media \
    MEDIA_DIR=/backend/media

RUN pip install --upgrade pip
COPY package.json /
COPY backend/requirements.txt ./
RUN pip install -r requirements.txt

COPY backend/ ./
COPY --from=frontend-builder /frontend/dist ./web/dist

# Managed llama-server (text GGUF + Vision) from the pinned runtime manifest. Override
# LLAMA_RUNTIME_KEY for other arches/backends (e.g. linux-arm64-cpu, linux-x64-vulkan).
COPY scripts/llama-runtime.json /tmp/llama-runtime.json
ARG LLAMA_RUNTIME_KEY=linux-x64-cpu
RUN python3 - "$LLAMA_RUNTIME_KEY" <<'PY'
import hashlib, json, os, shutil, sys, tarfile, tempfile, urllib.request
key = sys.argv[1]
d = json.load(open("/tmp/llama-runtime.json"))
a = d["assets"][key]; rel = d["release"]
url = f"https://github.com/ggml-org/llama.cpp/releases/download/{rel}/{a['name']}"
with tempfile.TemporaryDirectory() as td:
    p = os.path.join(td, a["name"])
    urllib.request.urlretrieve(url, p)
    assert hashlib.sha256(open(p, "rb").read()).hexdigest() == a["sha256"], "sha256 mismatch"
    with tarfile.open(p) as tf:
        tf.extractall(td, filter="data")
    for root, _, files in os.walk(td):
        if "llama-server" in files:
            for f in files:
                dst = os.path.join("/usr/local/bin", f)
                shutil.copy2(os.path.join(root, f), dst)
                os.chmod(dst, 0o755)
            break
    else:
        raise SystemExit(f"llama-server not found in {a['name']}")
PY
RUN rm /tmp/llama-runtime.json

RUN mkdir -p /backend/data/cache/fastembed /backend/data/cache/flashrank /backend/data/vectors \
    /backend/media/generated/images /backend/media/generated/documents /backend/media/uploads \
    /backend/models /backend/.secrets

ENV PYTHONPATH=/backend
ENV FASTEMBED_CACHE_PATH=/backend/data/cache/fastembed
ENV FLASHRANK_CACHE_PATH=/backend/data/cache/flashrank
ENV LANCE_DB_PATH=/backend/data/vectors

EXPOSE 7070

COPY docker-entrypoint.sh /
RUN chmod +x /docker-entrypoint.sh
ENTRYPOINT ["/docker-entrypoint.sh"]
