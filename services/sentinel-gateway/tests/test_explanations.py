"""Explanations of the gateway's decisions (US-06a.5, ADR-019).

The explanation service itself is tested in services/rag-service, and with the
gateway in tests/acceptance/test_at09_explanations.py. Here it is a stand-in.
"""

import logging
import threading
import uuid
from datetime import UTC, datetime

import httpx2
import pytest

from sentinel_contracts import (
    Decision,
    ExplainRequest,
    Explanation,
    ExplanationEvidence,
    ExplanationSource,
    GovernanceDecision,
    ProtectedActionRequest,
    ReasonCode,
)
from sentinel_gateway.audit import InMemoryAuditSink
from sentinel_gateway.checks import CheckRecord, Finding, Stage, objection
from sentinel_gateway.explanations import (
    ACTOR,
    EXPLAIN_PATH,
    ExplanationRecorder,
    ExplanationUnavailable,
    RagClient,
    explain_request,
)

CORRELATION_ID = "3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e"
DECIDED_AT = datetime(2027, 1, 15, 8, 0, tzinfo=UTC)
EXPORT_DENIED = "Exporting customer records in bulk is never allowed through an agent."
NOT_ALLOWED = "Vera is not allowed to use export_customers."
NEEDS_APPROVAL = "Refunds above 200.00 USD need a person's approval."


def to_explain(**changes):
    fields = {
        "correlation_id": CORRELATION_ID,
        "decision": "BLOCK",
        "reason_codes": ["POLICY_DENY"],
        "summary": EXPORT_DENIED,
        "tool_name": "export_customers",
        "task_type": "account_inquiry",
        **changes,
    }
    return ExplainRequest.model_validate(fields)


def explanation_for(request, **changes):
    fields = {
        "evidence": ExplanationEvidence(
            correlation_id=request.correlation_id,
            plain_english_reason="Bulk exports are never allowed [CDA-2.4].",
            evidence_ids=["CDA-2.4"],
            provider_model_version="groq/openai/gpt-oss-20b",
            generated_at=DECIDED_AT,
        ),
        "source": ExplanationSource.LLM,
        "retrieved": ["CDA-2.4", "AAP-2.1"],
        "corpus_sha256": "a" * 64,
        **changes,
    }
    return Explanation(**fields)


def decided(decision="BLOCK", reasons=("POLICY_DENY",), summary=EXPORT_DENIED):
    return GovernanceDecision(
        correlation_id=CORRELATION_ID,
        decision=decision,
        reason_codes=list(reasons),
        summary=summary,
        approval_id="APR-000007" if decision == "HUMAN_REVIEW" else None,
        decided_at=DECIDED_AT,
    )


def record(name, finding):
    return CheckRecord(name, Stage.HARD_RULE, finding)


class Explainer:
    """Explains every request the same way, or fails as told."""

    def __init__(self, failure=None):
        self.failure = failure
        self.requests = []

    def explain(self, request):
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        return explanation_for(request)

    def ready(self):
        return True


class HeldExplainer(Explainer):
    """Does not answer until ``release`` is set."""

    def __init__(self):
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()

    def explain(self, request):
        self.started.set()
        assert self.release.wait(5), "the test never released the explainer"
        return super().explain(request)


@pytest.fixture
def export_request(action):
    return ProtectedActionRequest.model_validate(
        action(tool_name="export_customers", arguments={}, provenance_labels={})
    )


class TestWhatIsSent:
    def test_a_refused_action_is_sent_with_every_objection_strongest_first(
        self, export_request
    ):
        records = [
            record("velocity", objection(Decision.HUMAN_REVIEW, ReasonCode.HIGH_RISK, summary=NEEDS_APPROVAL)),
            record("allowed_tools", Finding()),
            record("bank_policy", objection(Decision.BLOCK, ReasonCode.POLICY_DENY, summary=EXPORT_DENIED)),
            record("agent_tools", objection(Decision.BLOCK, ReasonCode.TOOL_NOT_ALLOWED, summary=NOT_ALLOWED)),
            record("repeat", objection(Decision.BLOCK, ReasonCode.POLICY_DENY, summary=EXPORT_DENIED)),
        ]  # fmt: skip
        decision = decided(reasons=("POLICY_DENY", "TOOL_NOT_ALLOWED", "HIGH_RISK"))

        sent = explain_request(decision, export_request, records)

        assert sent == to_explain(
            reason_codes=["POLICY_DENY", "TOOL_NOT_ALLOWED", "HIGH_RISK"],
            findings=[EXPORT_DENIED, NOT_ALLOWED, NEEDS_APPROVAL],
        )

    def test_the_tool_and_task_come_from_the_request(self, export_request):
        sent = explain_request(decided(), export_request, [])

        assert sent.tool_name == export_request.tool_name
        assert sent.task_type is export_request.task_type
        assert sent.findings == []

    def test_a_held_action_is_sent(self, export_request):
        sent = explain_request(
            decided("HUMAN_REVIEW", ("REFUND_OVER_LIMIT",), NEEDS_APPROVAL),
            export_request,
            [],
        )

        assert sent.decision is Decision.HUMAN_REVIEW

    def test_at_most_ten_findings_are_sent(self, export_request):
        records = [
            record(
                f"rule_{n}",
                objection(Decision.BLOCK, ReasonCode.POLICY_DENY, summary=f"Rule {n}."),
            )
            for n in range(12)
        ]

        sent = explain_request(decided(), export_request, records)

        assert sent.findings == [f"Rule {n}." for n in range(10)]

    def test_a_request_too_malformed_to_read_is_not_sent(self):
        assert explain_request(decided(), None, []) is None

    def test_a_decision_the_service_would_refuse_is_logged_and_not_sent(
        self, export_request, caplog
    ):
        records = [
            record("wordy", objection(Decision.BLOCK, ReasonCode.POLICY_DENY, summary="x" * 301))
        ]  # fmt: skip

        with caplog.at_level(logging.WARNING, logger="sentinel_gateway.explanations"):
            assert explain_request(decided(), export_request, records) is None
        assert "cannot be sent to be explained" in caplog.text


RAG_KEY = "rag-service-key-for-the-gateway-tests-012"


def client_answering(handler, service_key=RAG_KEY):
    return RagClient(
        "http://rag-service:8003",
        service_key=service_key,
        client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )


class TestTheClient:
    def test_it_posts_the_request_and_returns_the_explanation(self):
        request = to_explain()
        sent = []

        def answer(http_request):
            sent.append(http_request)
            body = explanation_for(request).model_dump(mode="json")
            return httpx2.Response(200, json=body)

        explanation = client_answering(answer).explain(request)

        assert explanation == explanation_for(request)
        assert sent[0].url == f"http://rag-service:8003{EXPLAIN_PATH}"
        assert ExplainRequest.model_validate_json(sent[0].content) == request
        assert sent[0].headers["X-Service-Key"] == RAG_KEY

    def test_without_a_key_it_sends_none(self):
        sent = []

        def answer(http_request):
            sent.append(http_request)
            return httpx2.Response(401, json={})

        with pytest.raises(ExplanationUnavailable, match="HTTP 401"):
            client_answering(answer, service_key=None).explain(to_explain())
        assert "X-Service-Key" not in sent[0].headers

    @pytest.mark.parametrize(
        ("answer", "message"),
        [
            (httpx2.Response(503, json={}), "answered with HTTP 503"),
            (httpx2.Response(200, content=b"not json"), "not an explanation"),
            (httpx2.Response(200, json={"evidence": {}}), "not an explanation"),
        ],
    )
    def test_an_answer_it_cannot_trust_is_unavailable(self, answer, message):
        client = client_answering(lambda _: answer)

        with pytest.raises(ExplanationUnavailable, match=message):
            client.explain(to_explain())

    def test_a_citation_that_was_not_retrieved_is_refused(self):
        request = to_explain()
        body = explanation_for(request).model_dump(mode="json")
        body["retrieved"] = ["AAP-2.1"]

        client = client_answering(lambda _: httpx2.Response(200, json=body))

        with pytest.raises(ExplanationUnavailable, match="not an explanation"):
            client.explain(request)

    def test_an_explanation_of_another_action_is_refused(self):
        other = to_explain(correlation_id=str(uuid.uuid4()))
        body = explanation_for(other).model_dump(mode="json")
        client = client_answering(lambda _: httpx2.Response(200, json=body))

        with pytest.raises(ExplanationUnavailable, match="a different action"):
            client.explain(to_explain())

    @pytest.mark.parametrize(
        ("error", "message"),
        [
            (httpx2.ConnectError("refused"), "could not be reached"),
            (httpx2.ReadTimeout("slow"), "did not answer in time"),
        ],
    )
    def test_no_answer_is_unavailable(self, error, message):
        def fail(_):
            raise error

        with pytest.raises(ExplanationUnavailable, match=message):
            client_answering(fail).explain(to_explain())

    @pytest.mark.parametrize(
        ("answer", "ready"),
        [(httpx2.Response(200), True), (httpx2.Response(503), False)],
    )
    def test_readiness_follows_the_service(self, answer, ready):
        assert client_answering(lambda _: answer).ready() is ready

    def test_an_unreachable_service_is_not_ready(self):
        def fail(_):
            raise httpx2.ConnectError("refused")

        assert client_answering(fail).ready() is False


class TestTheRecorder:
    def test_an_explanation_is_recorded_as_the_explanation_service_s_event(self):
        audit = InMemoryAuditSink()
        recorder = ExplanationRecorder(
            Explainer(), audit, workers=0, clock=lambda: DECIDED_AT.timestamp()
        )
        request = to_explain()

        recorder.submit(request)

        [event] = audit.events
        assert event.correlation_id == CORRELATION_ID
        assert event.event_type == "explanation_generated"
        assert event.actor == ACTOR == "rag-service"
        assert event.decision is None
        assert event.created_at == DECIDED_AT
        assert Explanation.model_validate(event.payload) == explanation_for(request)

    @pytest.mark.parametrize(
        ("failure", "logged"),
        [
            (ExplanationUnavailable("the explanation service could not be reached"), "could not be reached"),
            (RuntimeError("bug"), "RuntimeError: bug"),
        ],
    )  # fmt: skip
    def test_no_explanation_means_no_event_and_a_log_line(
        self, failure, logged, caplog
    ):
        audit = InMemoryAuditSink()
        recorder = ExplanationRecorder(Explainer(failure), audit, workers=0)

        recorder.submit(to_explain())

        assert audit.events == []
        assert f"no explanation for {CORRELATION_ID}" in caplog.text
        assert logged in caplog.text

    def test_an_explanation_the_audit_trail_cannot_take_is_logged(self, caplog):
        class DownAudit:
            def record(self, event):
                raise ConnectionError("database down")

        recorder = ExplanationRecorder(Explainer(), DownAudit(), workers=0)

        recorder.submit(to_explain())

        assert f"could not record the explanation for {CORRELATION_ID}" in caplog.text

    def test_with_workers_submit_returns_before_the_explanation(self):
        audit = InMemoryAuditSink()
        explainer = HeldExplainer()
        recorder = ExplanationRecorder(explainer, audit, workers=1)

        recorder.submit(to_explain())
        assert explainer.started.wait(5)
        assert audit.events == []

        explainer.release.set()
        assert recorder.wait_idle(5)
        assert [e.event_type for e in audit.events] == ["explanation_generated"]
        recorder.close()

    def test_past_the_backlog_limit_an_explanation_is_dropped(self, caplog):
        audit = InMemoryAuditSink()
        explainer = HeldExplainer()
        recorder = ExplanationRecorder(explainer, audit, workers=1, max_pending=1)
        first, second = to_explain(), to_explain(correlation_id=str(uuid.uuid4()))

        recorder.submit(first)
        recorder.submit(second)

        assert f"no explanation for {second.correlation_id}" in caplog.text
        assert "1 explanations are already waiting" in caplog.text
        explainer.release.set()
        assert recorder.wait_idle(5)
        assert [e.correlation_id for e in audit.events] == [first.correlation_id]
        recorder.close()

    def test_after_close_nothing_more_is_taken(self, caplog):
        audit = InMemoryAuditSink()
        recorder = ExplanationRecorder(Explainer(), audit, workers=1)
        recorder.close()

        recorder.submit(to_explain())

        assert recorder.wait_idle(1)
        assert audit.events == []
        assert "the gateway is shutting down" in caplog.text

    def test_close_waits_for_what_is_already_running(self):
        audit = InMemoryAuditSink()
        explainer = HeldExplainer()
        recorder = ExplanationRecorder(explainer, audit, workers=1)
        recorder.submit(to_explain())
        assert explainer.started.wait(5)

        threading.Timer(0.1, explainer.release.set).start()
        recorder.close(timeout=5)

        assert len(audit.events) == 1

    @pytest.mark.parametrize(("workers", "pending"), [(-1, 10), (1, 0)])
    def test_impossible_settings_are_refused(self, workers, pending):
        with pytest.raises(ValueError, match="workers must be 0 or more"):
            ExplanationRecorder(
                Explainer(), InMemoryAuditSink(), workers=workers, max_pending=pending
            )


class TestThroughTheGateway:
    def test_a_blocked_action_is_explained_after_it_is_stopped(
        self, evaluate, action, audit, explainer
    ):
        body = action(tool_name="wire_transfer")

        decision = evaluate(body).json()["decision"]

        trail = audit.for_correlation(body["correlation_id"])
        assert [e.event_type for e in trail] == [
            "action_received",
            "decision_made",
            "action_stopped",
            "explanation_generated",
        ]
        [sent] = explainer.requests
        assert sent.correlation_id == body["correlation_id"]
        assert sent.decision.value == decision["decision"] == "BLOCK"
        assert [r.value for r in sent.reason_codes] == decision["reason_codes"]
        assert sent.summary == decision["summary"]
        assert sent.findings == [decision["summary"]]
        assert trail[-1].payload["evidence"]["evidence_ids"] == ["AAP-2.1"]

    def test_an_action_allowed_within_policy_is_not_explained(
        self, evaluate, action, audit, explainer
    ):
        body = action()

        assert evaluate(body).json()["decision"]["decision"] == "ALLOW"
        assert explainer.requests == []
        assert "explanation_generated" not in [
            e.event_type for e in audit.for_correlation(body["correlation_id"])
        ]

    def test_a_request_too_malformed_to_read_is_not_explained(
        self, evaluate, action, explainer
    ):
        body = action()
        del body["tool_name"]

        assert evaluate(body).json()["decision"]["decision"] == "BLOCK"
        assert explainer.requests == []

    def test_a_repeated_request_is_not_explained_again(
        self, evaluate, action, explainer
    ):
        body = action(tool_name="wire_transfer")

        evaluate(body)
        assert evaluate(body).headers["X-Idempotent-Replay"] == "true"

        assert len(explainer.requests) == 1

    def test_without_an_explanation_the_decision_and_its_trail_stand(
        self, evaluate, action, audit, explainer, bank
    ):
        explainer.failure = ExplanationUnavailable("the service could not be reached")
        body = action(tool_name="wire_transfer")

        response = evaluate(body)

        assert response.status_code == 200
        assert response.json()["decision"]["reason_codes"] == ["UNKNOWN_TOOL"]
        assert [
            e.event_type for e in audit.for_correlation(body["correlation_id"])
        ] == [
            "action_received",
            "decision_made",
            "action_stopped",
        ]
        assert bank.calls == []

    def test_the_gateway_answers_without_waiting_for_the_explanation(
        self, make_gateway, evaluate, action, audit
    ):
        explainer = HeldExplainer()
        gateway = make_gateway(explainer=explainer, explanation_workers=1)
        body = action(tool_name="wire_transfer")

        response = evaluate(body, client=gateway)

        assert response.json()["decision"]["decision"] == "BLOCK"
        assert explainer.started.wait(5)
        trail = audit.for_correlation(body["correlation_id"])
        assert trail[-1].event_type == "action_stopped"

        explainer.release.set()
        assert gateway.app.state.explanations.wait_idle(5)
        trail = audit.for_correlation(body["correlation_id"])
        assert trail[-1].event_type == "explanation_generated"

    def test_readiness_reports_the_explanation_service_without_depending_on_it(
        self, make_gateway
    ):
        class Down(Explainer):
            def ready(self):
                return False

        response = make_gateway(explainer=Down()).get("/readyz")

        assert response.status_code == 200
        assert response.json()["status"] == "ready"
        assert response.json()["explanations"] == "unavailable"

    def test_shutting_down_waits_for_explanations_in_progress(
        self, make_gateway, evaluate, action, audit
    ):
        explainer = HeldExplainer()
        body = action(tool_name="wire_transfer")

        with make_gateway(explainer=explainer, explanation_workers=1) as gateway:
            evaluate(body, client=gateway)
            assert explainer.started.wait(5)
            threading.Timer(0.1, explainer.release.set).start()

        assert audit.for_correlation(body["correlation_id"])[-1].event_type == (
            "explanation_generated"
        )
