"""Asking what a service depends on whether it is ready (US-09.5, FR-19).

    policy = Dependency("the bank policy", opa.ready)
    trail = Dependency("the audit trail", store.ready)
    policy_ready, trail_ready = all_ready([policy, trail])

A service that is asked whether it is ready asks everything it depends on, all at once,
and answers within ``ANSWER_SECONDS`` whatever happens to them. One that has not
answered by then counts as not ready. Without that limit a stopped database makes the
service itself look stopped: whoever asked gives up before it can say what is missing.

Each change is logged once, so the log says when a dependency stopped and when it was
back.
"""

import logging
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from concurrent.futures import TimeoutError as NoAnswer
from typing import Any

log = logging.getLogger("sentinel_telemetry.readiness")

ANSWER_SECONDS = 1.5
"""Less than the two seconds the Compose health checks wait for an answer, the three of
the Kubernetes probes and the three of the dashboard's health panel."""
ASK_AGAIN_SECONDS = 30.0
"""How long a question may stay open before it is asked again on a new thread."""


class Dependency:
    """Something a service depends on, and how to ask whether it is ready.

    ``ask`` returns whether it is; an exception counts as no. A question that is still
    open is not asked a second time, so a dependency that never answers holds up one
    thread and not one for every health check.
    """

    def __init__(
        self,
        name: str,
        ask: Callable[[], Any],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self._ask = ask
        self._clock = clock
        self._lock = threading.Lock()
        self._open: Future[bool] | None = None
        self._asked_at = 0.0
        self._was_ready = True

    def ready(self) -> bool:
        return all_ready([self])[0]

    def question(self) -> Future[bool]:
        """Ask, or join the question that is still open."""
        with self._lock:
            now = self._clock()
            if (
                self._open is None
                or self._open.done()
                or now - self._asked_at >= ASK_AGAIN_SECONDS
            ):
                self._open, self._asked_at = Future(), now
                threading.Thread(
                    target=self._answer,
                    args=(self._open,),
                    name=f"readiness of {self.name}",
                    daemon=True,
                ).start()
            return self._open

    def heard(self, ready: bool) -> bool:
        """Log the answer if it changed, and return it."""
        with self._lock:
            changed, self._was_ready = ready != self._was_ready, ready
        if changed and ready:
            log.info("%s is ready again", self.name)
        elif changed:
            log.warning("%s is not ready", self.name)
        return ready

    def _answer(self, question: Future[bool]) -> None:
        try:
            ready = bool(self._ask())
        except Exception:
            log.exception("could not ask whether %s is ready", self.name)
            ready = False
        question.set_result(ready)


def all_ready(dependencies: Sequence[Dependency]) -> list[bool]:
    """Whether each one is ready, in their order, within ANSWER_SECONDS altogether."""
    questions = [dependency.question() for dependency in dependencies]
    deadline = time.monotonic() + ANSWER_SECONDS
    answers = []
    for question in questions:
        try:
            answers.append(question.result(max(0.0, deadline - time.monotonic())))
        except NoAnswer:
            answers.append(False)
    return [
        dependency.heard(ready)
        for dependency, ready in zip(dependencies, answers, strict=True)
    ]
