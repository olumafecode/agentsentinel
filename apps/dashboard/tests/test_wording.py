"""Plain-English wording, masking and form tokens."""

from datetime import datetime, timedelta, timezone

import pytest

from approval_service.masking import mask_text
from dashboard import wording
from dashboard.audit import EVENT_TYPES
from dashboard.health import Health
from dashboard.security import form_token, new_sign_in_token, same
from sentinel_contracts import (
    ApprovalOutcome,
    ApprovalStatus,
    AuditEventType,
    CheckerDecision,
    Decision,
    ExecutionStatus,
    IncidentKind,
    IncidentSeverity,
    IncidentStatus,
    MakerDecision,
    Provenance,
    QuarantineCause,
    ReasonCode,
    RiskBand,
    StaffRole,
    TaskType,
)


@pytest.mark.parametrize(
    ("table", "codes"),
    [
        (wording.STATUS, ApprovalStatus),
        (wording.ROLE, StaffRole),
        (wording.OUTCOME, ApprovalOutcome),
        (wording.REASON, ReasonCode),
        (wording.EVENT, AuditEventType),
        (wording.SEVERITY, IncidentSeverity),
        (wording.INCIDENT_STATUS, IncidentStatus),
        (wording.INCIDENT_KIND, IncidentKind),
        (wording.VERDICT, Decision),
        (wording.TASK, TaskType),
        (wording.ORIGIN, Provenance),
        (wording.EXECUTION, ExecutionStatus),
        (wording.RISK, RiskBand),
        (wording.QUARANTINE_CAUSE, QuarantineCause),
        (wording.HEALTH, Health),
    ],
)
def test_every_code_has_words(table, codes):
    assert set(table) == {code.value for code in codes}


def test_every_decision_has_words():
    expected = {d.value for d in MakerDecision} | {d.value for d in CheckerDecision}
    assert set(wording.DECISION) == expected


def test_the_audit_viewer_offers_every_event_type():
    assert set(EVENT_TYPES) == {kind.value for kind in AuditEventType}


def test_a_code_without_words_is_shown_as_it_is():
    assert wording.word(wording.TOOL, "new_tool") == "new_tool"
    assert wording.word(wording.STATUS, ApprovalStatus.EXPIRED) == "Lapsed"
    assert wording.word(wording.STATUS, None) == ""


@pytest.mark.parametrize(
    ("message", "shown"),
    [
        (
            "the staff ID or the password is wrong",
            "The staff ID or the password is wrong.",
        ),
        ("Already a sentence.", "Already a sentence."),
        ("  spaced out  ", "Spaced out."),
        ("", ""),
    ],
)
def test_messages_become_sentences(message, shown):
    assert wording.sentence(message) == shown


def test_times_are_shown_in_utc():
    moment = datetime(2027, 1, 15, 11, 5, tzinfo=timezone(timedelta(hours=2)))
    assert wording.when(moment) == "15 Jan 2027, 09:05 UTC"
    assert wording.when(moment, seconds=True) == "15 Jan 2027, 09:05:00 UTC"
    assert wording.when(None) == ""


@pytest.mark.parametrize(
    "text",
    [
        "Refund 750.00 to ACC-00000123 for TXN-0000004567.",
        "Dispute DSP-0000081 and ACC-12.",
        "Nothing to hide here.",
    ],
)
def test_masking_matches_the_approval_service(text):
    assert wording.mask(text) == mask_text(text)


def test_form_tokens_belong_to_one_sign_in():
    key = "k" * 32
    assert form_token(key, "st1.a") == form_token(key, "st1.a")
    assert form_token(key, "st1.a") != form_token(key, "st1.b")
    assert form_token(key, "st1.a") != form_token("j" * 32, "st1.a")
    assert new_sign_in_token() != new_sign_in_token()
    assert same("abc", "abc")
    assert not same("abc", "abd")
    assert not same("abc", None)
