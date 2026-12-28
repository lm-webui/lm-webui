"""Tool registry — registration, lookup, and enable/disable from config.tools.*.enabled."""
from __future__ import annotations

import logging

from .base import ToolDefinition

logger = logging.getLogger(__name__)

TOOLS: dict[str, ToolDefinition] = {
    "web_search": ToolDefinition("web_search", "Web Search", "search",
                                  "Search the web and read the top pages"),
    "url_fetch": ToolDefinition("url_fetch", "URL Fetch", "fetch",
                                "Fetch and read an explicit webpage URL"),
    "video": ToolDefinition("video", "Video Transcript", "video",
                            "Transcribe a linked YouTube video"),
}


def get_tool(tool_id: str) -> ToolDefinition | None:
    return TOOLS.get(tool_id)


def is_enabled(tool_id: str) -> bool:
    """Whether the tool is allowed to run. Absent/invalid config falls back to its default;
    a disabled tool is never routed to."""
    tool = TOOLS.get(tool_id)
    default = tool.enabled_default if tool else False
    try:
        from app.core.config_manager import get_config
        tools_cfg = getattr(get_config(), "tools", None)
        entry = getattr(tools_cfg, tool_id, None) if tools_cfg is not None else None
        if entry is not None:
            return bool(getattr(entry, "enabled", default))
    except Exception as exc:
        logger.warning("tools.%s config invalid (%s); using default %s", tool_id, exc, default)
    return default
