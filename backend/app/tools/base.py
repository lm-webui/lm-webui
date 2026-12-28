"""Common contracts for external tools."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ToolDefinition:
    id: str
    category: str
    enabled_default: bool = True


@dataclass
class ToolRequest:
    tool_id: str
    input: dict = field(default_factory=dict)
