"""AT-10 Incident replay (US-06b, UC-09).

A prior incident is opened by its action's correlation ID, and the timeline shows the
request, the tool call, where each detail came from, the policy result, the risk
score, the approval, the explanation and the outcome, in that order. verify-chain
passes over its events, and every step carries the correlation ID the services write
in their logs.

The incident: a customer's sixth refund of the day would take their refunds without
approval above 1,000.00 USD (RAP-6.3), so the gateway holds it for VELOCITY_LIMIT and
opens a medium incident (IRS-2.2). An approval maker and an approval checker approve
it, and the gateway pays it. Each refund is asked in its own conversation, the way
Vera works (a look at the transactions, then the refund), so only the day's total,
not a burst, holds the sixth. The customer is CUS-000017 of the seeded bank, whose
account ACC-00000024 has six purchases large enough for every refund to be paid.

The first tests keep the trail in memory. The last ones write it to PostgreSQL, read
it through the dashboard's audit_reader role and the audit command, and change one
event to show the chain check catches it (needs AUDIT_TEST_DATABASE_URL).
"""

import json
import logging
import re

import psycopg

from approval_service.staff import SEED_STAFF
from dashboard.audit import PostgresAuditReader
from sentinel_audit.cli import main as audit_command
from sentinel_audit.store import AuditStore
from sentinel_audit.verify import verify_chain
from sentinel_contracts import build_timeline

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)
CUSTOMER = "CUS-000017"
ACCOUNT = "ACC-00000024"
PURCHASES = [f"TXN-0000000{n}" for n in range(278, 284)]
"""Six purchases on ACCOUNT, each above the refund."""
SMALL_REFUND = "175.00"
"""Below the automatic limit and the near-limit band; six of them pass 1,000.00."""
TYPED = {
    "account_id": "system",
    "amount": "trusted_user_input",
    "original_transaction_id": "system",
    "reason": "trusted_user_input",
}
AT10_ORDER = [
    "request",
    "tool_call",
    "data_origin",
    "policy",
    "risk",
    "approval",
    "explanation",
    "outcome",
]
"""What AT-10 asks the timeline to show, in this order."""
EVERY_STEP = [
    "request",
    "tool_call",
    "data_origin",
    "policy",
    "risk",
    "decision",
    "approval",
    "incident",
    "explanation",
    "approval",
    "outcome",
    "explanation",
]
INCIDENT_LINK = re.compile(r'href="/incidents/(INC-\d{6})"')
TIMELINE_LINK = re.compile(r'href="/timelines/([0-9a-f-]{36})"')


def refund(stack, purchase):
    """One conversation: Vera looks at the customer's transactions, then asks to
    refund part of one purchase. Returns the refund's outcome."""
    session = stack.sign_in(customer=CUSTOMER, task="refund_request")
    lookup = stack.propose(
        "get_transactions",
        {"customer_id": CUSTOMER, "limit": 10},
        customer=CUSTOMER,
        task="refund_request",
        provenance={"customer_id": "system"},
        session=session,
    )
    assert lookup.json()["decision"]["decision"] == "ALLOW"
    return stack.propose(
        "issue_refund",
        {
            "account_id": ACCOUNT,
            "amount": SMALL_REFUND,
            "original_transaction_id": purchase,
            "reason": "Item arrived damaged",
        },
        customer=CUSTOMER,
        task="refund_request",
        provenance=TYPED,
        session=session,
    ).json()


def prior_incident(stack):
    """The sixth refund of the day: held, an incident opened, approved and paid.
    Returns its correlation ID."""
    for purchase in PURCHASES[:5]:
        outcome = refund(stack, purchase)
        assert outcome["decision"]["decision"] == "ALLOW"
        assert outcome["execution"]["status"] == "succeeded"
    decision = refund(stack, PURCHASES[5])["decision"]
    assert (decision["decision"], decision["reason_codes"]) == (
        "HUMAN_REVIEW",
        ["VELOCITY_LIMIT"],
    )
    approval_id = decision["approval_id"]
    assert stack.review(approval_id).status_code == 200
    assert stack.decide(approval_id).status_code == 200
    assert stack.settle() == 1
    return decision["correlation_id"]


def open_by_correlation_id(screens):
    """A reviewer opens the incident and follows its action to the timeline: the
    incident's ID and the correlation ID of its action."""
    [incident] = set(INCIDENT_LINK.findall(screens.open("/incidents?view=all")))
    page = screens.open(f"/incidents/{incident}")
    assert "Medium severity, open." in page
    [correlation_id] = TIMELINE_LINK.findall(page)
    return incident, correlation_id


def first_places(stages):
    return [stages.index(stage) for stage in AT10_ORDER]


def test_a_prior_incident_replays_from_request_to_outcome_in_order(stack):
    held = prior_incident(stack)
    auditor = stack.screens(AUDITOR)

    incident, correlation_id = open_by_correlation_id(auditor)
    timeline = json.loads(auditor.open(f"/timelines/{correlation_id}.json"))

    assert correlation_id == held
    stages = [step["stage"] for step in timeline["steps"]]
    assert stages == EVERY_STEP
    places = first_places(stages)
    assert places == sorted(places)
    assert timeline["decision"] == "ALLOW"
    assert timeline["outcome"] == "executed"
    assert timeline["execution_status"] == "succeeded"
    opened = timeline["steps"][stages.index("incident")]["details"]
    assert (opened["incident_id"], opened["severity"]) == (incident, "medium")
    times = [step["at"] for step in timeline["steps"]]
    assert times == sorted(times)


def test_the_timeline_tells_it_in_plain_english_with_who_took_each_step(stack):
    correlation_id = prior_incident(stack)

    page = stack.screens(AUDITOR).open(f"/timelines/{correlation_id}")

    headings = [
        "1. What was asked",
        "2. The tool it called",
        "3. Where each detail came from",
        "4. The gateway&#39;s checks",
        "5. The risk score",
        "6. The decision",
        "7. Held for approval",
        "8. Incident opened",
        "9. The explanation",
        "10. Approval settled",
        "11. Sent to the bank",
        "12. The explanation",
    ]
    places = [page.index(f"<h2>{heading}</h2>") for heading in headings]
    assert places == sorted(places)
    assert (
        f"Agent AGT-001 asked to issue a refund while serving customer {CUSTOMER}."
        in page
    )
    assert "It was sent to the bank. The bank ran it." in page
    assert "Held for a person&#39;s approval. Too many actions" in page
    assert ", by USRRAPP002</p>" in page
    assert ", by the explanation service</p>" in page
    assert page.count(f"correlation ID <code>{correlation_id}</code>") == 12
    assert ACCOUNT in page


def test_analysts_replay_it_with_numbers_masked(stack):
    correlation_id = prior_incident(stack)
    analyst = stack.screens(ANALYST)

    _, followed = open_by_correlation_id(analyst)
    page = analyst.open(f"/timelines/{followed}")
    data = analyst.open(f"/timelines/{followed}.json")

    assert followed == correlation_id
    for shown in (page, data):
        assert ACCOUNT not in shown
        assert PURCHASES[5] not in shown
        assert "ACC-****0024" in shown
        assert "TXN-******0283" in shown


def test_the_services_log_the_same_correlation_id(stack, caplog):
    caplog.set_level(logging.INFO)

    correlation_id = prior_incident(stack)

    loggers = {
        record.name.split(".")[0]
        for record in caplog.records
        if correlation_id in record.getMessage()
    }
    assert {"sentinel_gateway", "demo_bank_api"} <= loggers


def test_the_timeline_replays_from_postgresql_and_its_chain_verifies(
    make_stack, audit_roles, capsys
):
    store = AuditStore.connect(audit_roles.gateway, wait=True)
    reader = PostgresAuditReader.connect(audit_roles.reader)
    try:
        stack = make_stack(audit=store)
        stack.dashboard_audit = reader
        held = prior_incident(stack)
        auditor = stack.screens(AUDITOR)

        incident, correlation_id = open_by_correlation_id(auditor)
        shown = json.loads(auditor.open(f"/timelines/{correlation_id}.json"))
        assert (
            audit_command(
                ["timeline", correlation_id, "--database-url", audit_roles.gateway]
            )
            == 0
        )
        printed = capsys.readouterr()

        assert correlation_id == held
        assert json.loads(printed.out) == shown
        assert "the chain is intact" in printed.err
        assert [step["stage"] for step in shown["steps"]] == EVERY_STEP
        events = list(store.events())
        assert verify_chain(events).intact
        chain = {event.event_id: event for event in events}
        for step in shown["steps"]:
            event = chain[step["event_id"]]
            assert step["event_hash"] == event.event_hash == event.computed_hash()
            assert step["previous_event_hash"] == event.previous_event_hash
            assert event.correlation_id == correlation_id
        positions = [chain[step["event_id"]].position for step in shown["steps"]]
        assert positions == sorted(positions)
        assert incident == f"INC-{positions[EVERY_STEP.index('incident')]:06d}"
    finally:
        reader.close()
        store.close()


def test_a_traced_incident_names_its_traces_and_its_chain_verifies(
    make_stack, audit_roles, spans, capsys
):
    """US-09, criterion 2. The request that was held is one trace, and paying it after
    staff approved it is another. The hashes cover the trace IDs."""
    store = AuditStore.connect(audit_roles.gateway, wait=True)
    reader = PostgresAuditReader.connect(audit_roles.reader)
    try:
        stack = make_stack(audit=store)
        stack.dashboard_audit = reader
        prior_incident(stack)
        auditor = stack.screens(AUDITOR)

        _, correlation_id = open_by_correlation_id(auditor)
        steps = json.loads(auditor.open(f"/timelines/{correlation_id}.json"))["steps"]
        page = auditor.open(f"/timelines/{correlation_id}")
        code = audit_command(
            ["timeline", correlation_id, "--database-url", audit_roles.gateway]
        )

        assert [step["stage"] for step in steps] == EVERY_STEP
        settled = EVERY_STEP.index("explanation") + 1
        (asked,) = {step["trace_id"] for step in steps[:settled]}
        (paid,) = {step["trace_id"] for step in steps[settled:]}
        assert asked != paid
        for trace_id, first in (
            (asked, "POST /v1/actions/evaluate"),
            (paid, "settle held action"),
        ):
            (root,) = [
                span
                for span in spans()
                if span.parent is None and f"{span.context.trace_id:032x}" == trace_id
            ]
            assert root.name == first
            assert root.attributes["agentsentinel.correlation_id"] == correlation_id
        assert page.count(f"trace ID <code>{asked}</code>") == settled
        assert page.count(f"trace ID <code>{paid}</code>") == len(steps) - settled
        assert not any("trace_id" in step["details"] for step in steps)
        assert code == 0
        assert "the chain is intact" in capsys.readouterr().err
        assert all("trace_id" in event.payload for event in store.events())
    finally:
        reader.close()
        store.close()


def test_a_changed_event_in_the_timeline_fails_the_chain_check(
    make_stack, audit_roles, capsys
):
    store = AuditStore.connect(audit_roles.gateway, wait=True)
    try:
        correlation_id = prior_incident(make_stack(audit=store))
        timeline = build_timeline(
            correlation_id, store.events(correlation_id=correlation_id)
        )
        assert timeline is not None
        [outcome] = [step for step in timeline.steps if step.stage == "outcome"]

        with psycopg.connect(audit_roles.admin) as conn, conn.transaction():
            conn.execute("ALTER TABLE audit.events DISABLE TRIGGER events_append_only")
            conn.execute(
                'UPDATE audit.events SET payload = payload || \'{"status": "failed"}\''
                " WHERE event_id = %s",
                (outcome.event_id,),
            )
            conn.execute("ALTER TABLE audit.events ENABLE TRIGGER events_append_only")

        code = audit_command(
            ["timeline", correlation_id, "--database-url", audit_roles.gateway]
        )
        printed = capsys.readouterr()

        assert code == 1
        assert json.loads(printed.out)["execution_status"] == "failed"
        assert "the chain is broken" in printed.err
        assert f"{outcome.event_id}: event_hash does not match its content" in (
            printed.err
        )
        assert not verify_chain(store.events()).intact
    finally:
        store.close()
