"""The origin of each sensitive argument is recorded with every decision (US-02b, FR-05)."""

import pytest

from sentinel_contracts import ProtectedActionRequest
from sentinel_gateway.provenance import UNLABELLED, sensitive_origins
from sentinel_gateway.registry import ToolRegistry

TOOLS = ToolRegistry.load()


def decided(audit, body):
    [event] = [
        e
        for e in audit.for_correlation(body["correlation_id"])
        if e.event_type == "decision_made"
    ]
    return event


def test_each_sensitive_argument_is_recorded_with_its_label(
    evaluate, refund, refund_session, audit
):
    body = refund(
        provenance_labels={"account_id": "untrusted_content", "amount": "system"}
    )
    evaluate(body, session=refund_session)

    assert decided(audit, body).payload["sensitive_origins"] == {
        "account_id": "untrusted_content",
        "amount": "system",
    }


def test_a_sensitive_argument_without_a_label_is_recorded_as_unlabelled(
    evaluate, refund, refund_session, audit
):
    body = refund(provenance_labels={"account_id": "trusted_user_input"})
    evaluate(body, session=refund_session)

    assert decided(audit, body).payload["sensitive_origins"] == {
        "account_id": "trusted_user_input",
        "amount": UNLABELLED,
    }


def test_a_tool_without_sensitive_arguments_records_none(evaluate, action, audit):
    body = action()
    evaluate(body)

    assert decided(audit, body).payload["sensitive_origins"] == {}


@pytest.mark.parametrize(
    "change",
    [{"tool_name": "wire_transfer"}, {"provenance_labels": "not labels"}],
    ids=["unknown tool", "invalid request"],
)
def test_an_action_the_gateway_cannot_read_records_no_origins(
    evaluate, action, audit, change
):
    body = action(**change)
    evaluate(body)

    assert decided(audit, body).payload["sensitive_origins"] == {}


def test_only_arguments_the_action_has_are_recorded(refund):
    body = refund()
    del body["arguments"]["amount"]
    del body["provenance_labels"]["amount"]
    request = ProtectedActionRequest.model_validate(body)

    assert sensitive_origins(request, TOOLS["issue_refund"]) == {
        "account_id": "trusted_user_input"
    }
