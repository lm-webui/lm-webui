"""Common contracts for external tools."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolDefinition:
    id: str
    name: str
    category: str
    description: str = ""
    enabled_default: bool = True


@dataclass
class ToolRequest:
    tool_id: str
    input: dict = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)


@dataclass
class ToolResult:
    tool_id: str
    content: Any = None
    sources: list = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
