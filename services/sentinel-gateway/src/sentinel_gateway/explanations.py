"""Explanations of the gateway's decisions, written after the decision (US-06a.5).

Once an action has been decided, enforced and recorded, the gateway asks the
explanation service (services/rag-service, ADR-019) to explain the decision, and
records the answer in the audit trail as an ``explanation_generated`` event. Vera
never waits for it: the request runs on a worker thread after the gateway has
answered (ADR-004).

- Only a decision with something to explain is sent: BLOCK, HUMAN_REVIEW and
  QUARANTINE, and an ALLOW that followed a person's approval. An action allowed
  within policy is not, and neither is a request too malformed to name its tool and
  task; its decision_made event already says why it was blocked.
- The explanation never changes the decision or its audit trail, which is complete
  without it (sentinel_audit.completeness).
- The explanation service answers every valid request, with its fixed fallback when
  its own parts fail. When it cannot be reached at all, or answers with something
  the gateway cannot trust, nothing is recorded and the gap is logged.
- At most MAX_PENDING explanations wait for a worker. Past that, a new one is dropped
  and logged, so a burst of decisions cannot hold up the gateway or fill its memory.
"""

import logging
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import UTC, datetime
from typing import Protocol

import httpx2
from pydantic import ValidationError

from sentinel_contracts import (
    AuditEventType,
    AuditRecord,
    ExplainRequest,
    Explanation,
    GovernanceDecision,
    ProtectedActionRequest,
    ReasonCode,
)
from sentinel_contracts.explanations import MAX_FINDINGS
from sentinel_gateway.audit import AuditSink, record_event
from sentinel_gateway.checks import CheckRecord
from sentinel_gateway.measures import explained
from sentinel_telemetry import span
from sentinel_telemetry.outgoing import traced_client

EXPLAIN_PATH = "/v1/explain"
SERVICE_KEY_HEADER = "X-Service-Key"
DEFAULT_TIMEOUT_SECONDS = 20.0
"""Longer than the explanation service's slowest answer: it waits up to 8 seconds
for its language model and 5 for its database before it falls back."""
READY_TIMEOUT_SECONDS = 0.5
"""Kept short: the gateway's own readiness probe also waits for OPA and the risk
engine, and must answer within the 3 seconds Docker Compose allows it."""
DEFAULT_WORKERS = 2
MAX_PENDING = 100
ACTOR = "rag-service"
"""The explanation_generated event names the service that wrote the explanation;
the gateway records it on that service's behalf."""

log = logging.getLogger("sentinel_gateway.explanations")


class ExplanationUnavailable(Exception):
    """The explanation service gave no explanation the gateway can record."""


class ExplanationService(Protocol):
    """Explains a decision. RagClient in production."""

    def explain(self, request: ExplainRequest) -> Explanation:
        """Return the explanation. Raise ExplanationUnavailable if there is none."""
        ...

    def ready(self) -> bool:
        """True when the service answers."""
        ...


class RagClient:
    """Calls the explanation service over HTTP. Pass ``client`` to use a test client.

    ``service_key`` is RAG_SERVICE_KEY, sent in X-Service-Key with every request to
    explain (US-11a, ADR-009); without it the explanation service refuses them.
    """

    def __init__(
        self,
        base_url: str,
        *,
        service_key: str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        client: httpx2.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {SERVICE_KEY_HEADER: service_key} if service_key else {}
        self._owns_client = client is None
        self._client = client or traced_client(
            timeout=httpx2.Timeout(timeout_seconds), follow_redirects=False
        )

    def explain(self, request: ExplainRequest) -> Explanation:
        try:
            response = self._client.post(
                f"{self._base_url}{EXPLAIN_PATH}",
                json=request.model_dump(mode="json"),
                headers=self._headers,
            )
        except httpx2.TimeoutException as exc:
            raise ExplanationUnavailable(
                "the explanation service did not answer in time"
            ) from exc
        except httpx2.HTTPError as exc:
            raise ExplanationUnavailable(
                "the explanation service could not be reached"
            ) from exc
        if response.status_code != 200:
            raise ExplanationUnavailable(
                f"the explanation service answered with HTTP {response.status_code}"
            )
        try:
            explanation = Explanation.model_validate_json(response.content)
        except ValidationError as exc:
            raise ExplanationUnavailable(
                "the explanation service's answer is not an explanation"
            ) from exc
        if explanation.evidence.correlation_id != request.correlation_id:
            raise ExplanationUnavailable(
                "the explanation service explained a different action"
            )
        return explanation

    def ready(self) -> bool:
        # A client passed in, such as a test client, keeps its own timeouts.
        timeout = {"timeout": READY_TIMEOUT_SECONDS} if self._owns_client else {}
        try:
            response = self._client.get(f"{self._base_url}/readyz", **timeout)
        except httpx2.HTTPError:
            return False
        return response.status_code == 200

    def close(self) -> None:
        """Close the connection pool, unless the client was passed in."""
        if self._owns_client:
            self._client.close()


def explain_request(
    decision: GovernanceDecision,
    request: ProtectedActionRequest | None,
    records: Sequence[CheckRecord],
) -> ExplainRequest | None:
    """What to ask the explanation service about a decision, or None when there is
    nothing to explain.

    ``records`` are the checks' findings. The sentence of every check that objected
    goes with the request, those that asked for the strongest decision first, so the
    explanation can cover each reason and not only the first.
    """
    if request is None or set(decision.reason_codes) == {ReasonCode.WITHIN_POLICY}:
        return None
    objections = [record.finding for record in records if record.finding.objects]
    strongest = [f for f in objections if f.decision is decision.decision]
    others = [f for f in objections if f.decision is not decision.decision]
    findings = list(dict.fromkeys(f.summary for f in strongest + others))
    try:
        return ExplainRequest(
            correlation_id=decision.correlation_id,
            decision=decision.decision,
            reason_codes=decision.reason_codes,
            summary=decision.summary,
            findings=findings[:MAX_FINDINGS],
            tool_name=request.tool_name,
            task_type=request.task_type,
        )
    except ValidationError:
        log.warning(
            "the decision for %s cannot be sent to be explained",
            decision.correlation_id,
            exc_info=True,
        )
        return None


class ExplanationRecorder:
    """Asks for explanations and records them, on worker threads.

    With ``workers=0`` each explanation is asked for and recorded at once, before
    ``submit`` returns. The tests use that, so a trail is complete when they read it.
    """

    def __init__(
        self,
        service: ExplanationService,
        audit: AuditSink,
        *,
        workers: int = DEFAULT_WORKERS,
        max_pending: int = MAX_PENDING,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if workers < 0 or max_pending < 1:
            raise ValueError("workers must be 0 or more and max_pending at least 1")
        self._service = service
        self._audit = audit
        self._clock = clock
        self._max_pending = max_pending
        self._executor = (
            ThreadPoolExecutor(max_workers=workers, thread_name_prefix="explain")
            if workers
            else None
        )
        self._pending = 0
        self._closed = False
        self._idle = threading.Condition()

    @property
    def service(self) -> ExplanationService:
        return self._service

    def submit(self, request: ExplainRequest) -> None:
        """Explain and record one decision, now or on a worker thread."""
        if self._executor is None:
            self._record(request)
            return
        with self._idle:
            if self._closed:
                log.warning(
                    "no explanation for %s: the gateway is shutting down",
                    request.correlation_id,
                )
                return
            if self._pending >= self._max_pending:
                log.warning(
                    "no explanation for %s: %d explanations are already waiting",
                    request.correlation_id,
                    self._pending,
                )
                return
            self._pending += 1
        try:
            # The context holds the trace, so the explanation joins its decision's.
            self._executor.submit(copy_context().run, self._run, request)
        except RuntimeError:
            # Shut down between the check above and here.
            with self._idle:
                self._pending -= 1
                self._idle.notify_all()
            log.warning(
                "no explanation for %s: the gateway is shutting down",
                request.correlation_id,
            )

    def wait_idle(self, timeout: float | None = None) -> bool:
        """Wait until every submitted explanation has been recorded or given up.
        Returns False if ``timeout`` seconds pass first."""
        with self._idle:
            return self._idle.wait_for(lambda: self._pending == 0, timeout)

    def close(self, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> None:
        """Take no more explanations and give those waiting up to ``timeout`` seconds."""
        with self._idle:
            self._closed = True
        if not self.wait_idle(timeout):
            log.warning(
                "%d explanations were not recorded before shutdown", self._pending
            )
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)

    def _run(self, request: ExplainRequest) -> None:
        try:
            self._record(request)
        finally:
            with self._idle:
                self._pending -= 1
                self._idle.notify_all()

    def _record(self, request: ExplainRequest) -> None:
        with span("explain decision", correlation_id=request.correlation_id):
            explained(self._explain_and_record(request))

    def _explain_and_record(self, request: ExplainRequest) -> str:
        """Explain and record one decision, and say how that went (measures.py)."""
        try:
            explanation = self._service.explain(request)
        except ExplanationUnavailable as exc:
            log.warning("no explanation for %s: %s", request.correlation_id, exc)
            return "none"
        except Exception:
            log.exception("no explanation for %s", request.correlation_id)
            return "none"
        try:
            record_event(
                self._audit,
                AuditRecord(
                    correlation_id=request.correlation_id,
                    event_type=AuditEventType.EXPLANATION_GENERATED,
                    actor=ACTOR,
                    payload=explanation.model_dump(mode="json"),
                    created_at=datetime.fromtimestamp(self._clock(), tz=UTC),
                ),
            )
        except Exception:
            # The decision and its trail are already complete; the explanation is lost.
            log.exception(
                "could not record the explanation for %s", request.correlation_id
            )
            return "none"
        log.info(
            "explained %s (%s%s), citing %s",
            request.correlation_id,
            explanation.source.value,
            f", {explanation.fallback_reason.value}"
            if explanation.fallback_reason
            else "",
            ", ".join(explanation.evidence.evidence_ids),
        )
        return (explanation.fallback_reason or explanation.source).value
