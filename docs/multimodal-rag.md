---
title: Multimodal RAG
description: How uploaded documents and images are indexed and retrieved for chat context.
section: Project
order: 4
---

# Multimodal RAG

Upload a document or image and LM-WebUI indexes it for both text search and image search. Retrieval only runs when Smart-Modality decides a request needs it, so plain chat doesn't pay the cost of searching your files.

## Ingestion

```
Upload (chat composer)
  → save file → background worker
  → extract text (PDF/DOCX/XLSX/text · OCR via RapidOCR for images & scanned PDFs · ASR for audio)
  → chunk + embed
      ├─ granite (384-d) ──────────────→ LanceDB chunks_{user}
      ├─ SigLIP2 short text (768-d) ───→ LanceDB latent_text_{user}
      └─ SigLIP2 image (768-d) ────────→ LanceDB latent_vision_{user}
```

Each user gets their own tables. Images also store their OCR text as a short-text row, so the text around a figure is searchable too.

## Retrieval

```
Query (planner sets latent_retrieve)
  ├─ granite hybrid search (vector + keyword, RRF)
  ├─ SigLIP2 short-text search (top 10)
  └─ SigLIP2 image search (top 5) → matched images
        ↓
  FlashRank rerank (top 5) → trim to context budget
        ↓
  text chunks → prompt
  images → vision mode: attached to the VL model directly
           text mode:   described by the VL model, added as a context note
```

- When `rag.scope` is `conversation`, search is limited to the current conversation's uploads; otherwise it searches everything the user has uploaded.
- If SigLIP2 isn't downloaded yet, the first query skips the image search and answers from granite only instead of blocking on the download.

## Models

| Purpose | Model | Source | Cache |
|---|---|---|---|
| Text embeddings | `ibm-granite/granite-embedding-97m-multilingual-r2` (fastembed) | Hugging Face | `<data_dir>/cache/fastembed` |
| Text + image embeddings | `coalaura/siglip2-base-patch16-naflex-ONNX` (converted from `google/siglip2-base-patch16-naflex`) | Hugging Face (pinned revision, sha256-checked) | `<data_dir>/cache/siglip2` |
| Reranker | FlashRank `ms-marco-MultiBERT-L-12` | Hugging Face (`prithivida/flashrank`) | `<data_dir>/cache/flashrank` |
| OCR | RapidOCR (PP-OCRv6 det/cls/rec) | Bundled with the app | none |
| Audio transcription (optional) | faster-whisper `tiny` | Hugging Face | HF cache |

## Startup prewarm

On backend start, if RAG is enabled:

- granite, FlashRank, and RapidOCR are loaded (RapidOCR ships with the app, so nothing is downloaded).
- SigLIP2 files are downloaded only, no ONNX sessions, so no memory sits idle. Sessions load on the first embed.

Set `LMWEBUI_RAG_PREWARM=0` to skip prewarm entirely. In offline environments, the SigLIP2 download fails softly and retrieval falls back to granite text search.
