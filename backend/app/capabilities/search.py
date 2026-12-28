"""Compatibility shim — web search moved to app.tools.web_search."""
from app.tools.web_search import (  # noqa: F401
    REWRITE_INSTRUCTION,
    _clean_query,
    _rewrite_query,
    _sanitize_query,
    execute,
)
