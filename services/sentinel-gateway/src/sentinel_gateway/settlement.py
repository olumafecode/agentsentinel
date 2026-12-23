"""Paying or stopping a held action once staff have settled it (US-03.3, FR-11).

A worker thread asks the approval service every few seconds for the requests staff
have settled (ADR-020) and settles each one under the correlation ID it was held
under (ADR-021):

1. Take a lock named after the action, so that no other gateway settles it at the
   same time. The lock is in the audit database; a gateway that cannot take it skips
   the action this round.
2. Read the action's audit trail. If an earlier round already recorded the approval
   decision, finish that round instead of starting again (see below).
3. Decide. A rejected or lapsed request is stopped. An approved one is checked again
   first: the agent must still be active, the tool known, the bank policy must not
   block the call, and every record it names must still belong to the customer. The
   customer's session, the request's age and the risk score are not checked again,
   because the person who approved the action has judged it since. A rule that asks
   for a person's approval is satisfied by the approval just given.
4. Write approval_decided, with what the people decided and the decision now in
   force for the action, ALLOW or BLOCK.
5. For ALLOW, sign an execution token and forward the call to the bank, then write
   action_executed; otherwise write action_stopped.
6. If the outcome is an incident under the Incident Response Standard, write
   incident_opened, unless the action opened one when it was held: an action opens
   at most one (incidents.py, ADR-024).
7. Ask for the decision's explanation, and report the outcome to the approval
   service, which then stops handing the request out.

An action is never paid twice. If a round stops between step 4 and step 5, for
example because the gateway was restarted, the next round finds approval_decided
without the event that should follow it. For BLOCK it writes action_stopped. For
ALLOW the bank may or may not have run the call, so it does not forward it again: it
records the call as failed with ``gateway_interrupted`` ("the bank may have run it"),
the same way the gateway records a call the bank did not answer. Either way it then
goes on from step 6.
"""

import logging
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import JsonValue

from sentinel_audit.store import AuditStore
from sentinel_contracts import (
    ApprovalClosure,
    ApprovalKind,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
    AuditEventType,
    AuditRecord,
    Decision,
    ExecutionError,
    ExecutionResult,
    ExecutionStatus,
    GovernanceDecision,
    MakerDecision,
    ProtectedActionRequest,
    ReasonCode,
    SettledApproval,
    issue_token,
)
from sentinel_gateway.approvals import (
    MAX_SETTLED_BATCH,
    ApprovalDesk,
    ApprovalsUnavailable,
)
from sentinel_gateway.audit import AuditSink, AuditUnavailable, record_event
from sentinel_gateway.bank import BankClient
from sentinel_gateway.checks import ActionContext
from sentinel_gateway.config import Settings
from sentinel_gateway.containment import (
    AgentContainment,
    ContainmentTrail,
    NoContainment,
)
from sentinel_gateway.explanations import ExplanationRecorder, explain_request
from sentinel_gateway.history import NO_ACTIVITY
from sentinel_gateway.incidents import incident_for
from sentinel_gateway.orchestrator import Orchestrator, Verdict
from sentinel_gateway.registry import AgentRegistry, ToolRegistry
from sentinel_telemetry import about, note, span

ACTOR = "sentinel-gateway"
APPROVAL_SERVICE_ACTOR = "approval-service"
"""Who decided a request that lapsed: nobody did, so the service that expired it."""
DEFAULT_INTERVAL_SECONDS = 2.0
INTERRUPTED = ExecutionError(
    code="gateway_interrupted",
    message="the gateway stopped while forwarding this call; the bank may have run it",
)

_DECIDED = AuditEventType.APPROVAL_DECIDED.value
_INCIDENT_OPENED = AuditEventType.INCIDENT_OPENED.value
_FINAL = {
    AuditEventType.ACTION_EXECUTED.value: ApprovalOutcome.EXECUTED,
    AuditEventType.ACTION_STOPPED.value: ApprovalOutcome.STOPPED,
}
_STOPS = (Decision.BLOCK, Decision.QUARANTINE)
_FALLBACK_REASON = {
    ApprovalOutcome.EXECUTED: ReasonCode.APPROVED_BY_HUMAN,
    ApprovalOutcome.STOPPED: ReasonCode.DEPENDENCY_UNAVAILABLE,
}
"""The reason reported for a round finished from a trail that names none."""

log = logging.getLogger("sentinel_gateway.settlement")


@dataclass(frozen=True)
class TrailEvent:
    """One audit event of an action, as settlement reads it."""

    event_type: str
    decision: str | None
    payload: Mapping[str, Any]


class AuditTrail(Protocol):
    """Reads an action's audit events back and keeps two settlers apart."""

    def events(self, correlation_id: str) -> list[TrailEvent]:
        """The action's events, in the order they were written."""
        ...

    def exclusive(self, name: str) -> AbstractContextManager[bool]:
        """Hold the lock ``name`` while the block runs. Yields False, without
        waiting, when someone else holds it."""
        ...


def trail_for(sink: Any) -> AuditTrail:
    """The trail that matches an audit sink."""
    if isinstance(sink, AuditStore):
        return StoreTrail(sink)
    if hasattr(type(sink), "events"):
        return RecordedTrail(lambda: sink.events)
    return RecordedTrail(lambda: ())


class StoreTrail:
    """The trail in PostgreSQL. Its lock holds across every gateway that writes to
    the same database."""

    def __init__(self, store: AuditStore) -> None:
        self._store = store

    def events(self, correlation_id: str) -> list[TrailEvent]:
        return [
            TrailEvent(event.event_type, event.decision, event.payload or {})
            for event in self._store.events(correlation_id=correlation_id)
        ]

    def exclusive(self, name: str) -> AbstractContextManager[bool]:
        return self._store.exclusive(name)


class RecordedTrail:
    """The trail kept in memory by a local sink. Its lock holds within this process,
    which is the only one writing to that sink."""

    def __init__(self, records: Callable[[], Iterable[AuditRecord]]) -> None:
        self._records = records
        self._lock = threading.Lock()
        self._held: set[str] = set()

    def events(self, correlation_id: str) -> list[TrailEvent]:
        return [
            TrailEvent(
                record.event_type.value,
                record.decision.value if record.decision else None,
                record.payload,
            )
            for record in self._records()
            if record.correlation_id == correlation_id
        ]

    @contextmanager
    def exclusive(self, name: str) -> Iterator[bool]:
        with self._lock:
            held = name not in self._held
            self._held.add(name)
        try:
            yield held
        finally:
            if held:
                with self._lock:
                    self._held.discard(name)


@dataclass(frozen=True)
class _Resolution:
    """The decision now in force for a settled action, and what led to it."""

    decision: GovernanceDecision
    actor: str
    recheck: Verdict | None


class Settlement:
    """Settles the held actions staff have decided. Safe to run from one thread."""

    def __init__(
        self,
        *,
        approvals: ApprovalDesk,
        orchestrator: Orchestrator,
        agents: AgentRegistry,
        tools: ToolRegistry,
        bank: BankClient,
        audit: AuditSink,
        trail: AuditTrail,
        settings: Settings,
        containment: ContainmentTrail | None = None,
        explanations: ExplanationRecorder | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._approvals = approvals
        self._orchestrator = orchestrator
        self._agents = agents
        self._tools = tools
        self._bank = bank
        self._audit = audit
        self._trail = trail
        self._containment = containment or NoContainment()
        self._settings = settings
        self._explanations = explanations
        self._clock = clock

    def run_once(self, limit: int = MAX_SETTLED_BATCH) -> int:
        """Settle what the approval service has settled; return how many were
        closed. Whatever fails is left for the next round."""
        try:
            settled = self._approvals.settled(limit)
        except ApprovalsUnavailable as exc:
            log.warning("could not collect settled approvals: %s", exc)
            return 0
        closed = 0
        for item in settled:
            # A trace of its own: staff may decide long after the request that was
            # held. The correlation ID joins the two traces.
            with span("settle held action", approval_id=item.approval.approval_id):
                # In a context of its own, so what is logged after it is not said to
                # be about this action.
                closed += copy_context().run(self._settle_and_close, item)
        return closed

    def _settle_and_close(self, item: SettledApproval) -> bool:
        """Settle one action and tell the approval service; whether both were done."""
        about(item.approval.correlation_id)
        approval_id = item.approval.approval_id
        try:
            closure = self.settle(item)
        except Exception:
            log.exception("could not settle %s; trying again later", approval_id)
            return False
        if closure is None:
            return False
        note(outcome=closure.outcome.value)
        try:
            self._approvals.close_request(approval_id, closure)
        except ApprovalsUnavailable as exc:
            log.warning("could not close %s; trying again later: %s", approval_id, exc)
            return False
        return True

    def settle(self, item: SettledApproval) -> ApprovalClosure | None:
        """Pay or stop one settled action and say what was done, or None when
        another gateway is settling it now."""
        correlation_id = item.approval.correlation_id
        with self._trail.exclusive(f"settle:{correlation_id}") as held:
            if not held:
                log.info("%s is being settled elsewhere", item.approval.approval_id)
                return None
            events = self._trail.events(correlation_id)
            decided, final = _recorded(events)
            if decided is not None:
                return self._finish(item, decided, final)
            return self._settle(item)

    def _settle(self, item: SettledApproval) -> ApprovalClosure:
        approval, request = item.approval, item.request
        resolution = self._resolve(approval, request)
        decision = resolution.decision
        self._write(
            AuditEventType.APPROVAL_DECIDED,
            approval.correlation_id,
            actor=resolution.actor,
            decision=decision.decision,
            policy_version=decision.policy_version,
            payload=_decided_payload(approval, decision, resolution.recheck),
        )
        execution = None
        if decision.permits_execution:
            execution = self._execute(request, decision)
            self._final(
                AuditEventType.ACTION_EXECUTED,
                decision,
                {
                    **execution.model_dump(
                        mode="json",
                        include={"tool_name", "status", "http_status", "error"},
                    ),
                    "approval_id": approval.approval_id,
                },
            )
            outcome = ApprovalOutcome.EXECUTED
        else:
            self._final(
                AuditEventType.ACTION_STOPPED,
                decision,
                {
                    "reason_codes": [code.value for code in decision.reason_codes],
                    "approval_id": approval.approval_id,
                },
            )
            outcome = ApprovalOutcome.STOPPED
        self._open_incident(
            request, decision.decision, decision.reason_codes, execution
        )
        log.info(
            "%s for %s (%s): %s",
            outcome.value,
            approval.approval_id,
            approval.correlation_id,
            ", ".join(code.value for code in decision.reason_codes),
        )
        if self._explanations is not None:
            records = resolution.recheck.records if resolution.recheck else ()
            to_explain = explain_request(decision, request, records)
            if to_explain is not None:
                self._explanations.submit(to_explain)
        return self._closure(outcome, decision.reason_codes)

    def _resolve(
        self, approval: ApprovalRequest, request: ProtectedActionRequest
    ) -> _Resolution:
        noun = "refund" if approval.kind is ApprovalKind.REFUND else "action"
        if approval.status is ApprovalStatus.EXPIRED:
            return _Resolution(
                self._decision(
                    approval,
                    Decision.BLOCK,
                    [ReasonCode.APPROVAL_EXPIRED],
                    f"Nobody decided the held {noun} before it lapsed, so it did not "
                    "go ahead.",
                ),
                APPROVAL_SERVICE_ACTOR,
                None,
            )
        if approval.status is ApprovalStatus.REJECTED:
            declined = approval.maker_decision is MakerDecision.DECLINE
            who = "approval maker declined" if declined else "approval checker rejected"
            return _Resolution(
                self._decision(
                    approval,
                    Decision.BLOCK,
                    [ReasonCode.REJECTED_BY_HUMAN],
                    f"An {who} the {noun}, so it did not go ahead.",
                ),
                (approval.maker_id if declined else approval.checker_id) or ACTOR,
                None,
            )
        if approval.status is not ApprovalStatus.APPROVED:
            raise ValueError(f"{approval.approval_id} is not settled")
        verdict = self._recheck(request)
        checker = approval.checker_id or ACTOR
        if verdict.decision in _STOPS:
            return _Resolution(
                self._decision(
                    approval,
                    verdict.decision,
                    list(verdict.reasons),
                    verdict.summary,
                    policy_version=verdict.policy_version,
                ),
                checker,
                verdict,
            )
        people = (
            "An approval maker and an approval checker"
            if approval.kind is ApprovalKind.REFUND
            else "An approval checker"
        )
        return _Resolution(
            self._decision(
                approval,
                Decision.ALLOW,
                [ReasonCode.APPROVED_BY_HUMAN],
                f"{people} approved the {noun}, so it went ahead.",
                policy_version=verdict.policy_version,
                request=request,
            ),
            checker,
            verdict,
        )

    def _recheck(self, request: ProtectedActionRequest) -> Verdict:
        """The checks an approved action passes again before it is paid."""
        return self._orchestrator.decide(
            ActionContext(
                request=request,
                agent_id=request.agent_id,
                agent=self._agents.get(request.agent_id),
                tool=self._tools.get(request.tool_name),
                session=None,
                session_error=None,
                received_at=self._now(),
                activity=lambda: NO_ACTIVITY,
                containment=AgentContainment(self._containment, request.agent_id),
            )
        )

    def _decision(
        self,
        approval: ApprovalRequest,
        decision: Decision,
        reasons: list[ReasonCode],
        summary: str,
        *,
        policy_version: str | None = None,
        request: ProtectedActionRequest | None = None,
    ) -> GovernanceDecision:
        token = None
        if decision is Decision.ALLOW and request is not None:
            token = issue_token(
                key=self._settings.execution_token_key,
                correlation_id=request.correlation_id,
                tool_name=request.tool_name,
                arguments=request.arguments,
                customer_scope=request.customer_scope,
                audience=self._settings.bank_audience,
                now=self._clock(),
            )
        return GovernanceDecision(
            correlation_id=approval.correlation_id,
            decision=decision,
            reason_codes=list(dict.fromkeys(reasons)),
            summary=summary,
            policy_version=policy_version,
            approval_id=approval.approval_id,
            execution_token=token,
            decided_at=self._now(),
        )

    def _finish(
        self,
        item: SettledApproval,
        decided: TrailEvent,
        final: TrailEvent | None,
    ) -> ApprovalClosure:
        """Complete a round that an earlier one started, without paying again."""
        approval = item.approval
        reasons = _reasons(decided.payload)
        if final is not None:
            outcome = _FINAL[final.event_type]
            if outcome is ApprovalOutcome.STOPPED:
                reasons = _reasons(final.payload) or reasons
            return self._closure(outcome, reasons)
        if decided.decision == Decision.ALLOW.value:
            log.error(
                "%s was being paid when the gateway stopped; the bank may have run it, "
                "so it is not sent again. Check the bank before anything else is done.",
                approval.approval_id,
            )
            execution = ExecutionResult(
                status=ExecutionStatus.FAILED,
                tool_name=item.request.tool_name,
                error=INTERRUPTED,
                completed_at=self._now(),
            )
            self._write(
                AuditEventType.ACTION_EXECUTED,
                approval.correlation_id,
                decision=Decision.ALLOW,
                payload={
                    **execution.model_dump(
                        mode="json",
                        include={"tool_name", "status", "http_status", "error"},
                    ),
                    "approval_id": approval.approval_id,
                },
            )
            self._open_incident(item.request, Decision.ALLOW, reasons, execution)
            return self._closure(ApprovalOutcome.EXECUTED, reasons)
        stopped = Decision(decided.decision or Decision.BLOCK.value)
        self._write(
            AuditEventType.ACTION_STOPPED,
            approval.correlation_id,
            decision=stopped,
            payload={
                "reason_codes": [code.value for code in reasons],
                "approval_id": approval.approval_id,
            },
        )
        self._open_incident(item.request, stopped, reasons)
        return self._closure(ApprovalOutcome.STOPPED, reasons)

    def _execute(
        self, request: ProtectedActionRequest, decision: GovernanceDecision
    ) -> ExecutionResult:
        try:
            return self._bank.execute(
                request.tool_name, request.arguments, decision.execution_token or ""
            )
        except Exception:
            log.exception("forwarding %s failed", request.correlation_id)
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                tool_name=request.tool_name,
                error=ExecutionError(
                    code="gateway_error",
                    message="the gateway could not complete the call to the bank",
                ),
                completed_at=self._now(),
            )

    def _final(
        self,
        event_type: AuditEventType,
        decision: GovernanceDecision,
        payload: dict[str, JsonValue],
    ) -> None:
        try:
            self._write(
                event_type,
                decision.correlation_id,
                decision=decision.decision,
                payload=payload,
            )
        except AuditUnavailable:
            # The action has been paid or stopped; the outcome is still reported, and
            # the gap is logged for the operator, as for any other action.
            log.exception("final audit record lost for %s", decision.correlation_id)

    def _open_incident(
        self,
        request: ProtectedActionRequest,
        decision: Decision,
        reasons: Iterable[ReasonCode],
        execution: ExecutionResult | None = None,
    ) -> None:
        """Write incident_opened if the outcome is an incident and the action has
        none yet. Called while the action's lock is held."""
        correlation_id = request.correlation_id
        incident = incident_for(
            correlation_id,
            decision,
            reasons,
            agent_id=request.agent_id,
            tool_name=request.tool_name,
            execution=execution,
        )
        if incident is None:
            return
        try:
            events = self._trail.events(correlation_id)
        except Exception:
            log.exception("could not read %s to open its incident", correlation_id)
            return
        if any(event.event_type == _INCIDENT_OPENED for event in events):
            return
        try:
            self._write(
                AuditEventType.INCIDENT_OPENED,
                correlation_id,
                payload=incident.model_dump(mode="json"),
            )
        except AuditUnavailable:
            # The action has been paid or stopped; as with the final record, the gap
            # is logged for the operator.
            log.exception("incident record lost for %s", correlation_id)

    def _write(
        self,
        event_type: AuditEventType,
        correlation_id: str,
        *,
        payload: dict[str, JsonValue],
        actor: str = ACTOR,
        decision: Decision | None = None,
        policy_version: str | None = None,
    ) -> None:
        try:
            record_event(
                self._audit,
                AuditRecord(
                    correlation_id=correlation_id,
                    event_type=event_type,
                    actor=actor,
                    decision=decision,
                    policy_version=policy_version,
                    payload=payload,
                    created_at=self._now(),
                ),
            )
        except Exception as exc:
            raise AuditUnavailable(f"could not write {event_type.value}") from exc

    def _closure(
        self, outcome: ApprovalOutcome, reasons: Iterable[ReasonCode]
    ) -> ApprovalClosure:
        return ApprovalClosure(
            outcome=outcome,
            reason_codes=list(dict.fromkeys(reasons)) or [_FALLBACK_REASON[outcome]],
            closed_at=self._now(),
        )

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self._clock(), tz=UTC)


class SettlementWorker:
    """Runs a settlement round every ``interval_seconds`` on a thread of its own."""

    def __init__(
        self,
        settlement: Settlement,
        *,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be more than 0")
        self._settlement = settlement
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._loop, name="settlement", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float | None = None) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._settlement.run_once()
            except Exception:
                log.exception("a settlement round failed")
            self._stop.wait(self._interval)


def _recorded(events: list[TrailEvent]) -> tuple[TrailEvent | None, TrailEvent | None]:
    """The approval_decided event, if any, and the final event written after it."""
    decided_at = next(
        (i for i, event in enumerate(events) if event.event_type == _DECIDED), None
    )
    if decided_at is None:
        return None, None
    final = next(
        (event for event in events[decided_at + 1 :] if event.event_type in _FINAL),
        None,
    )
    return events[decided_at], final


def _reasons(payload: Mapping[str, Any]) -> list[ReasonCode]:
    codes = payload.get("reason_codes")
    if not isinstance(codes, list):
        return []
    known = {code.value for code in ReasonCode}
    return [ReasonCode(code) for code in codes if code in known]


def _decided_payload(
    approval: ApprovalRequest, decision: GovernanceDecision, recheck: Verdict | None
) -> dict[str, JsonValue]:
    """What approval_decided records: the people's steps, and the decision in force."""
    steps = approval.model_dump(mode="json")
    maker = (
        {
            "staff_id": steps["maker_id"],
            "decision": steps["maker_decision"],
            "comment": steps["maker_comment"],
            "decided_at": steps["made_at"],
        }
        if approval.maker_id is not None
        else None
    )
    checker = (
        {
            "staff_id": steps["checker_id"],
            "decision": steps["checker_decision"],
            "comment": steps["checker_comment"],
            "decided_at": steps["checked_at"],
        }
        if approval.checker_id is not None
        else None
    )
    return {
        "approval_id": approval.approval_id,
        "status": steps["status"],
        "kind": steps["kind"],
        "maker": maker,
        "checker": checker,
        "expires_at": steps["expires_at"],
        "reason_codes": [code.value for code in decision.reason_codes],
        "summary": decision.summary,
        "checks_before_payment": recheck.trace() if recheck is not None else None,
    }
