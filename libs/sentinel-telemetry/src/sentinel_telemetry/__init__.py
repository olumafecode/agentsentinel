"""Traces for every AgentSentinel service (US-09.1, ADR-029)."""

from sentinel_telemetry.tracing import (
    ENDPOINT_SETTING,
    HEALTH_PATHS,
    note,
    span,
    start,
    trace_id,
)

__version__ = "0.1.0"

__all__ = [
    "ENDPOINT_SETTING",
    "HEALTH_PATHS",
    "note",
    "span",
    "start",
    "trace_id",
]
