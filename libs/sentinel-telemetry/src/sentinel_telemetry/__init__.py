"""Traces and metrics for every AgentSentinel service (US-09.1, US-09.2, ADR-029)."""

from sentinel_telemetry.metrics import count, observe, timed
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
    "count",
    "note",
    "observe",
    "span",
    "start",
    "timed",
    "trace_id",
]
