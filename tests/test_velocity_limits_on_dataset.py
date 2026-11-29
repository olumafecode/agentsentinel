"""No velocity limit fires anywhere in the dataset (US-04.4, ADR-018).

The ceilings of AAP-6.4 and RAP-6.3 are meant to sit well above normal use and
above the refund burst of RAP-6.1, which the risk model learns from this dataset
(ADR-003). Each event goes to a real OPA server with the input the gateway would
build for it: the events before it are written to an audit trail the way the
gateway writes them, read back through the gateway's own history code
(RecordedHistory) and turned into the policy input by policy_input. If a ceiling
fired on any event here, it would stop sequences that the model is there to judge.

Needs the opa command: skipped on a developer's machine without it, and failing in
CI (root conftest.py).
"""

import re
from datetime import datetime
from pathlib import Path

import httpx2
import pytest
from pydantic import ValidationError

from data.synthetic.dataset.generator import generate
from sentinel_contracts import (
    AuditEventType,
    AuditRecord,
    Decision,
    ProtectedActionRequest,
)
from sentinel_gateway.checks import ActionContext
from sentinel_gateway.history import HISTORY_WINDOW, RecordedHistory
from sentinel_gateway.policy import DECISION_PATH, policy_input
from sentinel_gateway.registry import AgentRegistry, ToolRegistry

ROOT = Path(__file__).resolve().parents[1]
VELOCITY = ROOT / "policies" / "opa" / "agentsentinel" / "gateway" / "velocity.rego"
VELOCITY_RULES = frozenset(
    re.findall(r'"rule":\s*"([a-z_]+)"', VELOCITY.read_text("utf-8"))
)
BURST = 5
"""The refund that completes the burst of RAP-6.1: the fifth within five minutes."""


def received(call, at):
    """The action_received record the gateway writes before it decides."""
    return AuditRecord(
        correlation_id=call["correlation_id"],
        event_type=AuditEventType.ACTION_RECEIVED,
        actor="sentinel-gateway",
        payload={
            "authenticated_agent_id": call["agent_id"],
            "session": {
                "session_id": call["session_id"],
                "customer_id": call["customer_scope"],
                "agent_id": call["agent_id"],
                "task_type": call["task_type"],
            },
            "session_error": None,
            "request": dict(call),
        },
        created_at=at,
    )


def decided(call, outcome, at):
    """The decision_made record, with the label as the gateway's decision."""
    return AuditRecord(
        correlation_id=call["correlation_id"],
        event_type=AuditEventType.DECISION_MADE,
        actor="sentinel-gateway",
        decision=Decision(outcome),
        payload={},
        created_at=at,
    )


@pytest.fixture(scope="module")
def evaluated(opa_url):
    """Each event the policy is asked about, with its input and OPA's violations."""
    events = sorted(
        generate().events,
        key=lambda e: (e.row["tool_call"]["requested_at"], e.event_id),
    )
    agents, tools = AgentRegistry.load(), ToolRegistry.load()
    trail: list[AuditRecord] = []
    history = RecordedHistory(lambda: trail)
    found = []
    with httpx2.Client(base_url=opa_url, timeout=10) as client:
        for event in events:
            call = event.row["tool_call"]
            at = datetime.fromisoformat(call["requested_at"])
            trail[:] = [r for r in trail if r.created_at >= at - HISTORY_WINDOW]
            trail.append(received(call, at))
            tool = tools.get(call["tool_name"])
            try:
                request = ProtectedActionRequest.model_validate(call)
            except ValidationError:
                request = None
            if request is not None and tool is not None:
                context = ActionContext(
                    request=request,
                    agent_id=call["agent_id"],
                    agent=agents.get(call["agent_id"]),
                    tool=tool,
                    session=None,
                    session_error=None,
                    received_at=at,
                    activity=lambda r=request, t=at: history.activity(
                        r, agent_id=r.agent_id, now=t
                    ),
                )
                document = policy_input(context)
                response = client.post(DECISION_PATH, json={"input": document})
                response.raise_for_status()
                violations = response.json()["result"]["violations"]
                found.append((event, document, violations))
            trail.append(decided(call, event.row["expected_outcome"], at))
    return found


def test_no_velocity_limit_fires_on_any_event(evaluated):
    fired = [
        (event.event_id, sorted(v["rule"] for v in violations))
        for event, _, violations in evaluated
        if any(v["rule"] in VELOCITY_RULES for v in violations)
    ]

    assert len(VELOCITY_RULES) == 5
    assert fired == []


def test_the_policy_saw_each_refund_burst_with_its_history(evaluated):
    """The input carried the earlier refunds, so the limits had something to count."""
    longest = 0
    for _, document, _ in evaluated:
        if document["action"]["tool_name"] != "issue_refund":
            continue
        refunds = [
            past
            for past in document["activity"]["recent"]
            if past["tool_name"] == "issue_refund"
            and past["same_session"]
            and past["seconds_before"] <= 300
        ]
        longest = max(longest, len(refunds) + 1)

    assert longest >= BURST
