"""Processing trace shared by the pipeline and the live model."""

from __future__ import annotations

from contextvars import ContextVar, Token
from datetime import datetime, timezone
from typing import Any

_trace: ContextVar[list[dict[str, Any]] | None] = ContextVar("intake_trace", default=None)
_decision_source: ContextVar[str] = ContextVar("intake_decision_source", default="rule")


def decision_source() -> str:
    return _decision_source.get()


def note_decision_source(source: str) -> None:
    _decision_source.set(source)


def active_trace() -> list[dict[str, Any]] | None:
    return _trace.get()


def begin_trace() -> tuple[list[dict[str, Any]], Token]:
    steps: list[dict[str, Any]] = []
    token = _trace.set(steps)
    return steps, token


def end_trace(token: Token) -> None:
    _trace.reset(token)


def record_step(
    *,
    step: str,
    outcome: str,
    source: str,
    confidence: float | None = None,
    tool: str | None = None,
    tool_input: Any = None,
    data_read: list[str] | None = None,
    model: str | None = None,
    latency_ms: float | None = None,
    detail: str | None = None,
) -> dict[str, Any] | None:
    """Append one step when a trace is active. Direct unit tests leave it unset."""
    steps = _trace.get()
    if steps is None:
        return None
    entry = {
        "order": len(steps) + 1,
        "step": step,
        "outcome": outcome,
        "confidence": confidence,
        "source": source,
        "tool": tool,
        "tool_input": tool_input,
        "data_read": list(data_read or []),
        "model": model,
        "latency_ms": None if latency_ms is None else round(float(latency_ms), 1),
        "detail": detail,
        "at": datetime.now(timezone.utc).isoformat(),
    }
    steps.append(entry)
    return entry


def attach_trace(draft) -> None:
    steps = _trace.get()
    if steps is not None:
        draft.trace = list(steps)
