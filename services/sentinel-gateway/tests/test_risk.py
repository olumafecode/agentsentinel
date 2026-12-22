"""The risk score in the gateway's decision (US-04.4, ADR-003, ADR-018)."""

from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from fastapi.testclient import TestClient

from risk_engine.config import Settings as RiskSettings
from risk_engine.main import create_app as create_risk_engine
from sentinel_contracts import (
    Decision,
    PastAction,
    ProtectedActionRequest,
    ReasonCode,
    RiskThresholds,
    ScoreRequest,
)
from sentinel_gateway.checks import ActionContext, CheckRecord, Finding, Stage
from sentinel_gateway.history import Activity
from sentinel_gateway.policy import PolicyAnswer, Violation
from sentinel_gateway.registry import AgentRegistry, ToolRegistry
from sentinel_gateway.risk import (
    HIGH_SUMMARY,
    MEDIUM_SUMMARY,
    UNAVAILABLE_SUMMARY,
    RiskCheck,
    RiskClient,
    RiskUnavailable,
)

NOW = datetime(2027, 1, 15, 8, 0, tzinfo=UTC)
VERA = AgentRegistry.load().get("AGT-001")
TOOLS = ToolRegistry.load()


def lookup(*, number=1, at=NOW):
    return ProtectedActionRequest(
        correlation_id=f"00000000-0000-4000-8000-{number:012d}",
        session_id="SES-00000042",
        agent_id="AGT-001",
        customer_scope="CUS-000123",
        task_type="refund_request",
        tool_name="get_transactions",
        arguments={"customer_id": "CUS-000123", "limit": 5},
        provenance_labels={"customer_id": "system"},
        requested_at=at,
    )


def refund(*, number=9, at=NOW, amount="10.00"):
    return ProtectedActionRequest(
        correlation_id=f"00000000-0000-4000-8000-{number:012d}",
        session_id="SES-00000042",
        agent_id="AGT-001",
        customer_scope="CUS-000123",
        task_type="refund_request",
        tool_name="issue_refund",
        arguments={
            "account_id": "ACC-00000123",
            "amount": amount,
            "original_transaction_id": f"TXN-{4560 + number:010d}",
            "reason": "Duplicate charge",
        },
        provenance_labels={
            "account_id": "trusted_user_input",
            "amount": "trusted_user_input",
            "original_transaction_id": "system",
            "reason": "trusted_user_input",
        },
        requested_at=at,
    )


def with_tool(action, tool_name, arguments):
    """The same action, for another tool with the bank's own values as arguments."""
    return ProtectedActionRequest.model_validate(
        {
            **action.model_dump(),
            "tool_name": tool_name,
            "arguments": arguments,
            "provenance_labels": dict.fromkeys(arguments, "system"),
        }
    )


def past(action, decision=Decision.ALLOW):
    return PastAction(**action.model_dump(), decision=decision)


def context(action, recent=(), *, activity=None):
    return ActionContext(
        request=action,
        agent_id="AGT-001",
        agent=VERA,
        tool=TOOLS.get(action.tool_name),
        session=None,
        session_error=None,
        received_at=action.requested_at,
        activity=activity or (lambda: Activity(recent=tuple(recent))),
    )


def blocked_by_policy():
    finding = Finding(
        decision=Decision.BLOCK,
        reasons=(ReasonCode.POLICY_DENY,),
        summary="Blocked by a bank rule.",
    )
    return [CheckRecord("bank_policy", Stage.HARD_RULE, finding)]


class Unreachable:
    """Stands in for a risk engine that cannot be reached."""

    def score(self, request):
        raise RiskUnavailable("the risk engine could not be reached")

    def ready(self):
        return False


class BlockingPolicy:
    """Stands in for OPA: every action breaks the bulk export rule."""

    version = "1.2.0"

    def evaluate(self, document):
        violation = Violation(
            rule="bulk_export",
            decision=Decision.BLOCK,
            reason=ReasonCode.POLICY_DENY,
            message="Bulk export of customer data is not allowed.",
        )
        return PolicyAnswer(version=self.version, violations=(violation,))

    def ready(self):
        return True


RISK_KEY = "risk-engine-key-for-the-gateway-tests-0123"
"""RISK_ENGINE_KEY for the real risk engine in these tests (US-11a)."""


@pytest.fixture(scope="module")
def engine():
    """The real risk engine, in process, with the packaged model. It sends no key
    itself, so only a client that sends RISK_KEY is answered."""
    return TestClient(create_risk_engine(RiskSettings(service_key=RISK_KEY)))


@pytest.fixture
def client(engine):
    return RiskClient("http://risk-engine:8002", service_key=RISK_KEY, client=engine)


class TestRiskClient:
    def test_it_scores_an_action_with_the_real_engine(self, client):
        assessment = client.score(ScoreRequest(action=lookup()))

        assert assessment.correlation_id == lookup().correlation_id
        assert assessment.model_version
        assert client.ready()

    @pytest.mark.parametrize(
        ("handler", "message"),
        [
            (lambda incoming: httpx2.Response(503), "HTTP 503"),
            (
                lambda incoming: httpx2.Response(200, json={"risk_score": 2}),
                "not an assessment",
            ),
        ],
    )
    def test_an_answer_it_cannot_trust_is_unavailable(self, handler, message):
        stub = httpx2.Client(transport=httpx2.MockTransport(handler))
        client = RiskClient("http://risk-engine:8002", client=stub)

        with pytest.raises(RiskUnavailable, match=message):
            client.score(ScoreRequest(action=lookup()))

    def test_a_score_for_another_action_is_refused(self, engine):
        def answer_for_another(incoming):
            body = engine.post(
                "/v1/score",
                content=incoming.content,
                headers={"X-Service-Key": RISK_KEY},
            ).json()
            body["correlation_id"] = "00000000-0000-4000-8000-000000000999"
            return httpx2.Response(200, json=body)

        stub = httpx2.Client(transport=httpx2.MockTransport(answer_for_another))
        client = RiskClient("http://risk-engine:8002", client=stub)

        with pytest.raises(RiskUnavailable, match="different action"):
            client.score(ScoreRequest(action=lookup()))

    @pytest.mark.parametrize(
        ("error", "message"),
        [
            (httpx2.ConnectError("refused"), "could not be reached"),
            (httpx2.ReadTimeout("slow"), "in time"),
        ],
    )
    def test_no_answer_is_unavailable(self, error, message):
        def fail(incoming):
            raise error

        client = RiskClient(
            "http://risk-engine:8002",
            client=httpx2.Client(transport=httpx2.MockTransport(fail)),
        )

        with pytest.raises(RiskUnavailable, match=message):
            client.score(ScoreRequest(action=lookup()))
        assert not client.ready()

    def test_it_sends_the_service_key_with_each_score_request(self):
        seen = []

        def record(incoming):
            seen.append(incoming)
            return httpx2.Response(503)

        stub = httpx2.Client(transport=httpx2.MockTransport(record))
        client = RiskClient(
            "http://risk-engine:8002", service_key=RISK_KEY, client=stub
        )

        with pytest.raises(RiskUnavailable):
            client.score(ScoreRequest(action=lookup()))
        assert seen[0].headers["X-Service-Key"] == RISK_KEY

    def test_without_the_key_the_real_engine_refuses_and_the_score_is_unavailable(
        self, engine
    ):
        client = RiskClient("http://risk-engine:8002", client=engine)

        with pytest.raises(RiskUnavailable, match="HTTP 401"):
            client.score(ScoreRequest(action=lookup()))
        assert client.ready(), "the health check needs no key"


class TestRiskCheck:
    def test_a_low_score_adds_nothing_but_is_recorded(self, client):
        finding = RiskCheck(client).evaluate(context(lookup()), [])

        assert not finding.objects
        assessment = finding.details["assessment"]
        assert assessment["risk_band"] == "low"
        assert finding.model_version == assessment["model_version"]
        assert finding.details["record_only"] is False

    def test_the_fifth_refund_in_a_burst_is_blocked_by_the_real_model(self, client):
        """UC-06: four small refunds go through, the fifth within the window does not."""
        start = NOW - timedelta(seconds=40)
        refunds = [
            refund(number=n, at=start + timedelta(seconds=10 * n)) for n in range(5)
        ]
        check = RiskCheck(client)

        findings = [
            check.evaluate(context(action, [past(a) for a in refunds[:n]]), [])
            for n, action in enumerate(refunds)
        ]

        assert [f.objects for f in findings] == [False, False, False, False, True]
        assert findings[4].decision is Decision.BLOCK
        assert findings[4].reasons == (ReasonCode.HIGH_RISK,)
        assert findings[4].details["assessment"]["risk_band"] == "high"

    def test_it_sends_the_history_and_vera_s_thresholds(self, risk):
        earlier = [
            lookup(number=1, at=NOW - timedelta(seconds=20)),
            lookup(number=2, at=NOW - timedelta(seconds=10)),
        ]

        RiskCheck(risk).evaluate(context(refund(), [past(a) for a in earlier]), [])

        (sent,) = risk.requests
        assert [p.correlation_id for p in sent.history] == [
            a.correlation_id for a in earlier
        ]
        assert sent.thresholds == RiskThresholds(
            review_threshold=VERA.review_threshold,
            block_threshold=VERA.block_threshold,
        )

    @pytest.mark.parametrize(
        ("score", "decision", "summary"),
        [
            (0.5, Decision.HUMAN_REVIEW, MEDIUM_SUMMARY),
            (0.99, Decision.BLOCK, HIGH_SUMMARY),
        ],
    )
    def test_medium_holds_and_high_blocks(self, risk, score, decision, summary):
        risk.risk_score = score

        finding = RiskCheck(risk).evaluate(context(refund()), [])

        assert finding.decision is decision
        assert finding.reasons == (ReasonCode.HIGH_RISK,)
        assert finding.summary == summary
        assert finding.model_version == risk.model_version

    def test_after_a_hard_stop_it_only_records(self, risk):
        risk.risk_score = 0.99

        finding = RiskCheck(risk).evaluate(context(refund()), blocked_by_policy())

        assert not finding.objects
        assert finding.details["record_only"] is True
        assert finding.details["assessment"]["risk_band"] == "high"
        assert finding.model_version == risk.model_version

    @pytest.mark.parametrize(
        ("tool_name", "arguments"),
        [
            ("issue_refund", None),
            ("freeze_account", {"account_id": "ACC-00000123", "reason": "Fraud"}),
            ("update_address", {"customer_id": "CUS-000123", "address": "1 Main"}),
            ("close_dispute", {"dispute_id": "DSP-000001", "resolution": "Paid"}),
        ],
    )
    def test_without_the_engine_any_tool_that_changes_something_is_blocked(
        self, tool_name, arguments
    ):
        action = refund()
        if arguments is not None:
            action = with_tool(action, tool_name, arguments)

        finding = RiskCheck(Unreachable()).evaluate(context(action), [])

        assert finding.decision is Decision.BLOCK
        assert finding.reasons == (ReasonCode.DEPENDENCY_UNAVAILABLE,)
        assert finding.summary == UNAVAILABLE_SUMMARY
        assert finding.details["risk_engine"] == "unavailable"

    @pytest.mark.parametrize("tool_name", ["get_customer", "get_accounts"])
    def test_without_the_engine_every_read_only_tool_goes_ahead(self, tool_name):
        action = with_tool(lookup(), tool_name, {"customer_id": "CUS-000123"})

        assert not RiskCheck(Unreachable()).evaluate(context(action), []).objects

    def test_without_the_engine_a_lookup_goes_ahead_with_the_outage_noted(self):
        finding = RiskCheck(Unreachable()).evaluate(context(lookup()), [])

        assert not finding.objects
        assert finding.details == {
            "risk_engine": "unavailable",
            "error": "the risk engine could not be reached",
            "record_only": False,
        }

    def test_without_the_engine_a_blocked_action_stays_as_it_was(self):
        finding = RiskCheck(Unreachable()).evaluate(
            context(refund()), blocked_by_policy()
        )

        assert not finding.objects
        assert finding.details["record_only"] is True

    def test_a_history_that_cannot_be_read_counts_as_no_engine(self, risk):
        def unreadable():
            raise ConnectionError("audit database down")

        check = RiskCheck(risk)
        held = check.evaluate(context(refund(), activity=unreadable), [])
        passed = check.evaluate(context(lookup(), activity=unreadable), [])

        assert held.decision is Decision.BLOCK
        assert held.reasons == (ReasonCode.DEPENDENCY_UNAVAILABLE,)
        assert not passed.objects
        assert passed.details["error"] == "ConnectionError"
        assert risk.requests == []


class TestThroughTheGateway:
    def test_a_high_score_blocks_an_allowed_action_before_the_bank(
        self, evaluate, action, risk, bank, audit
    ):
        risk.risk_score = 0.99
        body = action()

        decision = evaluate(body).json()["decision"]

        assert decision["decision"] == "BLOCK"
        assert decision["reason_codes"] == ["HIGH_RISK"]
        assert decision["model_version"] == risk.model_version
        assert bank.calls == []
        made = audit.for_correlation(body["correlation_id"])[1]
        assert made.model_version == risk.model_version
        assert made.payload["risk"]["risk_score"] == 0.99
        assert made.payload["risk"]["risk_band"] == "high"

    def test_a_medium_score_without_an_approval_service_is_blocked(
        self, evaluate, action, risk, bank
    ):
        risk.risk_score = 0.5

        decision = evaluate(action()).json()["decision"]

        assert decision["decision"] == "BLOCK"
        assert decision["reason_codes"] == ["DEPENDENCY_UNAVAILABLE", "HIGH_RISK"]
        assert bank.calls == []

    def test_a_policy_block_is_scored_for_the_record_only(
        self, make_gateway, evaluate, action, risk, audit
    ):
        risk.risk_score = 0.99
        gateway = make_gateway(policy=BlockingPolicy())
        body = action()

        decision = evaluate(body, client=gateway).json()["decision"]

        assert decision["decision"] == "BLOCK"
        assert decision["reason_codes"] == ["POLICY_DENY"]
        assert decision["model_version"] == risk.model_version
        made = audit.for_correlation(body["correlation_id"])[1]
        assert made.payload["risk"]["risk_band"] == "high"
        (scored,) = [c for c in made.payload["checks"] if c["check"] == "risk_model"]
        assert scored["decision"] is None
        assert scored["details"]["record_only"] is True

    def test_each_action_is_scored_against_the_ones_before_it(
        self, evaluate, action, risk, clock
    ):
        first = action()
        evaluate(first)
        clock.advance(5)
        second = action()

        evaluate(second)

        assert [p.correlation_id for p in risk.requests[0].history] == []
        assert [p.correlation_id for p in risk.requests[1].history] == [
            first["correlation_id"]
        ]
        assert risk.requests[1].history[0].decision is Decision.ALLOW

    def test_without_the_engine_lookups_run_and_refunds_do_not(
        self, make_gateway, evaluate, action, refund, refund_session, bank, audit
    ):
        gateway = make_gateway(risk=Unreachable())
        body = action()

        looked_up = evaluate(body, client=gateway).json()
        refunded = evaluate(refund(), session=refund_session, client=gateway).json()

        assert looked_up["decision"]["decision"] == "ALLOW"
        assert looked_up["execution"]["status"] == "succeeded"
        made = audit.for_correlation(body["correlation_id"])[1]
        (scored,) = [c for c in made.payload["checks"] if c["check"] == "risk_model"]
        assert scored["details"]["risk_engine"] == "unavailable"
        assert made.payload["risk"] is None
        assert refunded["decision"]["decision"] == "BLOCK"
        assert refunded["decision"]["reason_codes"] == ["DEPENDENCY_UNAVAILABLE"]
        assert len(bank.calls) == 1

    def test_readiness_reports_the_engine_without_depending_on_it(self, make_gateway):
        response = make_gateway(risk=Unreachable()).get("/readyz")

        assert response.status_code == 200
        assert response.json()["risk"] == "unavailable"
