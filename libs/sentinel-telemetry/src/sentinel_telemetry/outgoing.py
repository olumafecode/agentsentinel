"""Calls to another service, as steps of the current trace (US-09.1, ADR-029).

A module of its own because only the gateway and the dashboard call other services
with httpx2; the other services do not install it.
"""

from typing import Any

import httpx2
from opentelemetry import propagate, trace
from opentelemetry.trace import SpanKind, StatusCode

from sentinel_telemetry.tracing import span


def traced_client(**options: Any) -> httpx2.Client:
    """An ``httpx2.Client`` whose calls join the current trace."""
    return httpx2.Client(transport=TracedTransport(), **options)


class TracedTransport(httpx2.BaseTransport):
    """Records each call and sends its trace along, in the W3C ``traceparent`` header.

    A call made outside a trace, such as a readiness check or the settlement worker
    asking for new decisions, is sent as it is, so it does not start a trace.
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
            response = self._transport.handle_request(request)
            call.set_attribute("http.response.status_code", response.status_code)
            if response.status_code >= 500:
                call.set_attribute("error.type", str(response.status_code))
                call.set_status(StatusCode.ERROR)
            return response

    def close(self) -> None:
        self._transport.close()
