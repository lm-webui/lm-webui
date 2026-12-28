"""Execution contracts shared by modality capabilities and external tools."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TaskType(str, Enum):
    MODALITY = "modality"
    TOOL = "tool"


class TaskStatus(str, Enum):
    PENDING = "pending"
    VALIDATING = "validating"
    READY = "ready"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


# Allowed lifecycle transitions. Anything else is a bug, not a state to tolerate.
_TRANSITIONS = {
    TaskStatus.PENDING: {TaskStatus.VALIDATING, TaskStatus.CANCELLED},
    TaskStatus.VALIDATING: {TaskStatus.READY, TaskStatus.FAILED, TaskStatus.CANCELLED},
    TaskStatus.READY: {TaskStatus.RUNNING, TaskStatus.CANCELLED},
    TaskStatus.RUNNING: {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED},
    TaskStatus.COMPLETED: set(),
    TaskStatus.FAILED: set(),
    TaskStatus.CANCELLED: set(),
}


@dataclass
class ExecutionTask:
    """One planned unit of work: an internal modality capability or an external tool."""
    id: str
    type: TaskType
    target: str                      # executor key in app.execution.registry
    stage: str = ""                  # SSE status stage (ModelEvent.status)
    message: str = ""                # SSE status message
    input: dict = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)
    timeout: float | None = None     # seconds; None = no timeout (local runtimes / ASR can be slow)
    retries: int = 0                 # extra attempts after a raised failure (idempotent tools only)
    status: TaskStatus = TaskStatus.PENDING
    started_at: float = 0.0
    duration_ms: int | None = None

    def transition(self, new: TaskStatus) -> None:
        if new not in _TRANSITIONS[self.status]:
            raise ValueError(
                f"invalid task transition {self.status.value} -> {new.value} ({self.id})"
            )
        self.status = new

    def mark_started(self) -> None:
        self.started_at = time.monotonic()

    def mark_duration(self) -> None:
        if self.started_at:
            self.duration_ms = int((time.monotonic() - self.started_at) * 1000)


@dataclass
class ExecutionResult:
    """Normalized outcome of one task, preserving provenance and errors."""
    task_id: str
    status: TaskStatus
    output: Any = None
    sources: list = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    error: str | None = None
