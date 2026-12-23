"""Starting a service's logs, traces and metrics (US-09, ADR-029).

Logs are JSON lines on standard output everywhere. Traces and metrics are recorded, and
logs sent as well as written, only where OTEL_EXPORTER_OTLP_ENDPOINT names the
OpenTelemetry collector to send them to. Without it, as in the public demo, the
OpenTelemetry SDK is never imported.
"""

import os
import threading
from collections.abc import Collection

from fastapi.telemetry import TelemetryConfig

from sentinel_telemetry.logs import write_json_lines

ENDPOINT_SETTING = "OTEL_EXPORTER_OTLP_ENDPOINT"
"""OpenTelemetry's own setting: the collector's address, such as http://lgtm:4318."""
HEALTH_PATHS = frozenset({"/healthz", "/readyz"})
"""Asked every few seconds by Docker, Kubernetes, Render and the dashboard, so they
are neither traced nor measured, and logged only when they fail."""

_lock = threading.Lock()
_started = False


def start(
    service: str,
    version: str,
    *,
    own_traces: bool = False,
    quiet: Collection[str] = (),
) -> TelemetryConfig:
    """Write the service's logs as JSON lines, start sending its traces, metrics and
    logs if a collector is set, and return its settings for ``FastAPI(telemetry=...)``.

    With ``own_traces`` every request starts a new trace, whatever trace its caller
    says it belongs to. The gateway uses it: its callers are agents, which it does
    not trust to name the trace their action is recorded under. ``quiet`` names more
    paths to leave out, besides the health checks.
    """
    global _started
    untraced = HEALTH_PATHS | set(quiet)
    with _lock:
        write_json_lines(service, untraced)
        if not _started and os.environ.get(ENDPOINT_SETTING, "").strip():
            # Imported here, so a service that sends nothing does not load the SDK.
            from sentinel_telemetry.export import send

            send(service, version, own_traces=own_traces)
            _started = True
    return {
        "tracing": True,
        "metrics": True,
        "logs": False,
        "operation_spans": False,
        "auto_configure": False,
        "exclude": lambda scope: scope.get("path") in untraced,
    }
