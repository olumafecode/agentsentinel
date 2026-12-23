"""Calls to another service, traced and timed (US-09.1, US-09.2, ADR-029).

A module of its own because only the gateway and the dashboard call other services
with httpx2; the other services do not install it.
"""

import time
from typing import Any

import httpx2
from opentelemetry import propagate, trace
from opentelemetry.trace import SpanKind, StatusCode

from sentinel_telemetry.metrics import observe
from sentinel_telemetry.tracing import span


def traced_client(**options: Any) -> httpx2.Client:
    """An ``httpx2.Client`` whose calls join the current trace."""
    return httpx2.Client(transport=TracedTransport(), **options)


class TracedTransport(httpx2.BaseTransport):
    """Records each call and sends its trace along, in the W3C ``traceparent`` header.

    A call made outside a trace, such as a readiness check or the settlement worker
    asking for new decisions, is sent as it is: it starts no trace and is not timed.
    """

    def __init__(self, transport: httpx2.BaseTransport | None = None) -> None:
        self._transport = transport or httpx2.HTTPTransport()

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        if not trace.get_current_span().is_recording():
            return self._transport.handle_request(request)
        url = request.url
        with span(f"{request.method} {url.host}", kind=SpanKind.CLIENT) as call:
            call.set_attributes(
                {
                    "http.request.method": request.method,
                    "server.address": url.host,
                    "url.path": url.path,
                }
            )
            if url.port is not None:
                call.set_attribute("server.port", url.port)
            propagate.inject(request.headers)
            started = time.perf_counter()
            facts = {
                "http.request.method": request.method,
                "server.address": url.host,
            }
            try:
                response = self._transport.handle_request(request)
                facts["http.response.status_code"] = str(response.status_code)
                if response.status_code >= 500:
                    facts["error.type"] = str(response.status_code)
                    call.set_attribute("error.type", str(response.status_code))
                    call.set_status(StatusCode.ERROR)
                call.set_attribute("http.response.status_code", response.status_code)
                return response
            except Exception as exc:
                facts["error.type"] = type(exc).__name__
                raise
            finally:
                observe(
                    "http.client.request.duration",
                    time.perf_counter() - started,
                    **facts,
                )

    def close(self) -> None:
        self._transport.close()
