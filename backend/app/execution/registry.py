"""Executor registry — modality capabilities and external tools share one lookup."""
from __future__ import annotations

from typing import Callable

_EXECUTORS: dict[str, Callable] = {}


def register(target: str, fn: Callable) -> None:
    _EXECUTORS[target] = fn


def unregister(target: str) -> None:
    _EXECUTORS.pop(target, None)


def get_executor(target: str) -> Callable | None:
    if not _EXECUTORS:
        _load()
    return _EXECUTORS.get(target)


def _load() -> None:
    """Register the built-in executors. Imports are deferred so importing the registry
    (e.g. from the planner via the Tool Router) never pulls in provider/runtime modules."""
    from app.capabilities import file_context, retrieve, retrieve_multimodal, vision
    from app.tools import url_fetch, video, web_search

    for name, fn in {
        "file_context": file_context.execute,
        "retrieve": retrieve.execute,
        "latent_retrieve": retrieve_multimodal.execute,
        "vision": vision.execute,
        "web_search": web_search.execute,
        "url_fetch": url_fetch.execute,
        "video": video.execute,
    }.items():
        _EXECUTORS.setdefault(name, fn)
