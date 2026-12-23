"""Logs, traces and metrics for every AgentSentinel service (US-09, ADR-029)."""

from sentinel_telemetry.logs import about
from sentinel_telemetry.metrics import count, observe, timed
from sentinel_telemetry.startup import ENDPOINT_SETTING, HEALTH_PATHS, start
from sentinel_telemetry.tracing import note, span, trace_id

__version__ = "0.1.0"

__all__ = [
    "ENDPOINT_SETTING",
    "HEALTH_PATHS",
    "about",
    "count",
    "note",
    "observe",
    "span",
    "start",
    "timed",
    "trace_id",
]
