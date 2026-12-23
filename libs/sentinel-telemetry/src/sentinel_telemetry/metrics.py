"""Counting and timing what a service does (US-09.2, ADR-029).

FastAPI measures the requests a service receives. ``count`` and ``observe`` add what
only this project knows, such as each decision and how long it took. Prometheus shows
``agentsentinel.decisions`` as ``agentsentinel_decisions_total``, and a time such as
``agentsentinel.decision.duration`` as ``agentsentinel_decision_duration_seconds``.

Every different set of facts is a series Prometheus keeps, so a fact must have few
values and never one a caller can choose freely: a decision or a check's name, not a
correlation ID or an amount. Like spans, metrics hold nothing about a customer.

Without a collector nothing is measured, as nothing is traced.
"""

import os
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from opentelemetry import metrics
from opentelemetry.metrics import (
    CallbackOptions,
    Counter,
    Histogram,
    Meter,
    MeterProvider,
    Observation,
)

DURATION_BUCKETS = (
    *(0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.15),
    *(0.2, 0.25, 0.3, 0.4, 0.5, 0.75, 1.0, 2.5, 5.0, 10.0),
)
"""Where a time is counted, in seconds: from half a millisecond, for a check that only
compares values, with a step at 0.3, the most a decision should take at p95 (NFR-02)."""

MEMORY = Path("/proc/self/statm")
"""Where Linux, and so every container, says how much memory a process uses."""


class _Instruments:
    """One provider's counters and histograms, each made the first time it is used."""

    def __init__(self, provider: MeterProvider) -> None:
        self.provider = provider
        self._meter: Meter = provider.get_meter("sentinel_telemetry")
        self._lock = threading.Lock()
        self._counters: dict[str, Counter] = {}
        self._histograms: dict[str, Histogram] = {}

    def counter(self, name: str) -> Counter:
        with self._lock:
            if name not in self._counters:
                self._counters[name] = self._meter.create_counter(name)
            return self._counters[name]

    def histogram(self, name: str) -> Histogram:
        with self._lock:
            if name not in self._histograms:
                self._histograms[name] = self._meter.create_histogram(
                    name,
                    unit="s",
                    explicit_bucket_boundaries_advisory=DURATION_BUCKETS,
                )
            return self._histograms[name]


_instruments: _Instruments | None = None


def _current() -> _Instruments:
    """The instruments of the provider in use, which changes once, at start()."""
    global _instruments
    provider = metrics.get_meter_provider()
    found = _instruments
    if found is None or found.provider is not provider:
        found = _instruments = _Instruments(provider)
    return found


def count(name: str, amount: int = 1, **facts: str) -> None:
    """Add to a counter. Adding 0 when a service starts makes the series exist, so
    Prometheus sees the first real event as an increase."""
    _current().counter(name).add(amount, facts)


def observe(name: str, seconds: float, **facts: str) -> None:
    """Record how long something took."""
    _current().histogram(name).record(seconds, facts)


@contextmanager
def timed(name: str, **facts: str) -> Iterator[None]:
    """Record how long the work inside takes, whether it succeeds or fails."""
    started = time.perf_counter()
    try:
        yield
    finally:
        observe(name, time.perf_counter() - started, **facts)


def watch_process(provider: MeterProvider) -> None:
    """Measure this process's CPU time and memory each time metrics are sent. A
    service is one Python process, which runs on one core at a time, so one second of
    CPU time per second means it is full."""
    meter = provider.get_meter("sentinel_telemetry")
    meter.create_observable_counter(
        "process.cpu.time",
        callbacks=[_cpu_seconds],
        unit="s",
        description="CPU time this service has used.",
    )
    meter.create_observable_up_down_counter(
        "process.memory.usage",
        callbacks=[_memory_bytes],
        unit="By",
        description="Memory this service is using.",
    )


def _cpu_seconds(_: CallbackOptions) -> Iterable[Observation]:
    return [Observation(time.process_time())]


def _memory_bytes(_: CallbackOptions) -> Iterable[Observation]:
    try:
        resident_pages = int(MEMORY.read_text(encoding="ascii").split()[1])
    except (OSError, ValueError, IndexError):
        return []  # not Linux: a service run on Windows or macOS by hand
    return [Observation(resident_pages * os.sysconf("SC_PAGE_SIZE"))]
