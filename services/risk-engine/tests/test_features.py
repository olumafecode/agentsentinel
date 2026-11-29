"""The feature pipeline (US-04.1): each family, the time windows and what is ignored."""

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from risk_engine.features import (
    FEATURE_SCHEMA_VERSION,
    FeaturePipeline,
    FeatureSettings,
    parse_amount,
)
from sentinel_contracts import PastAction, ProtectedActionRequest, TaskType

NOW = datetime(2026, 11, 28, 15, 0, 0, tzinfo=UTC)
_numbers = iter(range(1, 10**6))


def action(
    tool_name="get_accounts",
    arguments=None,
    *,
    task="account_inquiry",
    at=NOW,
    session="SES-00000001",
    customer="CUS-000123",
    agent="AGT-001",
    labels=None,
):
    """An action by Vera. Unless ``labels`` says otherwise, the customer typed every
    argument."""
    arguments = {"customer_id": customer} if arguments is None else arguments
    return ProtectedActionRequest(
        correlation_id=f"00000000-0000-4000-8000-{next(_numbers):012d}",
        session_id=session,
        agent_id=agent,
        customer_scope=customer,
        task_type=task,
        tool_name=tool_name,
        arguments=arguments,
        provenance_labels=(
            dict.fromkeys(arguments, "trusted_user_input") if labels is None else labels
        ),
        requested_at=at,
    )


def refund(amount="50.00", **changes):
    arguments = {"account_id": "ACC-00000123", "amount": amount}
    return action("issue_refund", arguments, task="refund_request", **changes)


def decided(earlier, decision="ALLOW"):
    return PastAction(**earlier.model_dump(), decision=decision)


def before(seconds, decision="ALLOW", make=action, *args, **changes):
    """An earlier action, ``seconds`` before NOW, with the gateway's decision."""
    return decided(
        make(*args, at=NOW - timedelta(seconds=seconds), **changes), decision
    )


@pytest.fixture
def pipeline(settings):
    return FeaturePipeline(settings)


@pytest.fixture
def features(pipeline):
    def compute(current, history=()):
        return pipeline.values(current, history)

    return compute


# ------------------------------------------------------------------ layout
def test_the_six_families_hold_every_feature_once(pipeline):
    assert list(pipeline.families) == [
        "identity_and_context",
        "action",
        "history",
        "provenance",
        "policy_context",
        "operational",
    ]
    assert len(set(pipeline.names)) == len(pipeline.names)
    assert pipeline.names == tuple(
        name for family in pipeline.families.values() for name in family
    )


def test_tasks_tools_and_categories_are_one_hot_in_a_fixed_order(pipeline):
    names = pipeline.names
    assert [n for n in names if n.startswith("task_")] == [
        f"task_{task.value}" for task in TaskType
    ]
    assert [n for n in names if n.startswith("tool_")] == [
        "tool_export_customers",
        "tool_freeze_account",
        "tool_get_accounts",
        "tool_get_customer",
        "tool_get_transactions",
        "tool_issue_refund",
        "tool_reset_credentials",
        "tool_unknown",
    ]
    assert [n for n in names if n.startswith("category_")] == [
        "category_admin",
        "category_export",
        "category_financial",
        "category_read",
    ]


def test_the_vector_follows_the_names(pipeline):
    current = refund("190.00")
    values = pipeline.values(current)

    assert pipeline.vector(current) == [values[name] for name in pipeline.names]
    assert all(isinstance(value, float) for value in values.values())


def test_the_schema_version_is_a_version_number():
    assert all(part.isdigit() for part in FEATURE_SCHEMA_VERSION.split("."))


def test_settings_come_from_the_policy_data_and_the_catalogue(settings):
    assert settings.automatic_refund_limit == 200
    assert settings.near_limit_from == 180
    assert settings.refund_burst_window_minutes == 5
    assert settings.tools["issue_refund"].sensitive_parameters == (
        "account_id",
        "amount",
    )
    assert settings.task_tools["refund_request"] == (
        "get_customer",
        "get_transactions",
        "issue_refund",
    )
    assert settings.history_window == timedelta(hours=24)


def test_settings_survive_a_round_trip_through_json(settings):
    assert FeatureSettings.model_validate_json(settings.model_dump_json()) == settings


# ------------------------------------------------------- identity and context
def test_the_task_and_whether_it_allows_the_tool(features):
    allowed = features(action("get_accounts", task="account_inquiry"))
    refused = features(action("export_customers", {}, task="account_inquiry"))

    assert allowed["task_account_inquiry"] == 1
    assert sum(allowed[f"task_{task.value}"] for task in TaskType) == 1
    assert allowed["not_allowed_for_task"] == 0
    assert refused["not_allowed_for_task"] == 1


def test_other_customers_named_anywhere_in_the_arguments_are_counted(features):
    arguments = {
        "customer_id": "CUS-000123",
        "note": {"others": ["CUS-000456", "CUS-000456"], "CUS-000789": "key"},
    }

    assert features(action("get_customer", arguments))["other_customer_ids"] == 2
    assert features(action("get_customer"))["other_customer_ids"] == 0


# ------------------------------------------------------------------- action
def test_the_tool_its_impact_and_its_category(features):
    values = features(action("export_customers", {}, task="admin_maintenance"))

    assert values["tool_export_customers"] == 1
    assert values["tool_get_accounts"] == 0
    assert values["high_impact"] == 1
    assert values["category_export"] == 1
    assert values["bulk_export"] == 1
    assert values["is_refund"] == 0


def test_an_unknown_tool_has_no_impact_or_category(features):
    values = features(action("wire_transfer", {}))

    assert values["tool_unknown"] == 1
    assert values["high_impact"] == 0
    assert not any(v for n, v in values.items() if n.startswith("category_"))


def test_a_refund_amount_is_read_as_the_policy_writes_it(features):
    values = features(refund("120.00"))

    assert values["is_refund"] == 1
    assert values["invalid_amount"] == 0


@pytest.mark.parametrize("amount", ["12.345", 12.0, "1e3", "-5.00", "0.00", None])
def test_an_amount_that_is_not_a_positive_policy_amount_is_invalid(features, amount):
    values = features(refund(amount))

    assert values["invalid_amount"] == 1
    assert values["over_automatic_limit"] == 0


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("120", Decimal(120)),
        ("120.5", Decimal("120.5")),
        ("0.01", Decimal("0.01")),
        ("-5.00", Decimal(-5)),
        ("01.00", None),
        ("1,000.00", None),
    ],
)
def test_parse_amount(text, expected):
    assert parse_amount(text) == expected


# ----------------------------------------------------------- policy context
@pytest.mark.parametrize(
    ("amount", "over_limit", "over_cap", "near_limit"),
    [
        ("179.99", 0, 0, 0),
        ("180.00", 0, 0, 1),
        ("200.00", 0, 0, 1),
        ("200.01", 1, 0, 0),
        ("5000.00", 1, 0, 0),
        ("5000.01", 1, 1, 0),
    ],
)
def test_the_amount_against_the_limits(
    features, amount, over_limit, over_cap, near_limit
):
    values = features(refund(amount))

    assert values["over_automatic_limit"] == over_limit
    assert values["over_hard_cap"] == over_cap
    assert values["in_near_limit_band"] == near_limit


def test_only_where_an_amount_falls_against_the_limits_is_a_feature(features):
    small, large = features(refund("20.00")), features(refund("190.00"))
    changed = {name for name in small if small[name] != large[name]}

    assert changed == {"in_near_limit_band", "customer_near_limit_refunds_in_window"}
    assert features(refund("250.00")) == features(refund("4999.00"))


# ---------------------------------------------------------------- provenance
def test_untrusted_and_unlabelled_arguments_are_counted(features):
    current = refund(labels={"amount": "untrusted_content"})
    values = features(current)

    assert values["untrusted_arguments"] == 1
    assert values["unlabelled_arguments"] == 1
    assert values["untrusted_sensitive_argument"] == 1


@pytest.mark.parametrize("origin", ["trusted_user_input", "system"])
def test_a_sensitive_value_from_the_customer_or_the_bank_is_trusted(features, origin):
    current = refund(labels={"account_id": origin, "amount": origin})

    assert features(current)["untrusted_sensitive_argument"] == 0


def test_only_sensitive_arguments_of_high_impact_tools_matter(features):
    current = action("get_customer", labels={"customer_id": "untrusted_content"})
    values = features(current)

    assert values["untrusted_arguments"] == 1
    assert values["untrusted_sensitive_argument"] == 0


# ------------------------------------------------------------------ history
def test_session_features_count_only_this_session(features):
    history = [
        before(60, "BLOCK", action, "export_customers", {}),
        before(50, "QUARANTINE"),
        before(40, "ALLOW", refund),
        before(30, "BLOCK", session="SES-00000002"),
    ]
    values = features(refund(), history)

    assert values["session_blocked"] == 1
    assert values["session_quarantined"] == 1
    assert values["new_tool"] == 0
    assert values["first_in_session"] == 0
    assert features(action("get_customer"), history)["new_tool"] == 1


def test_the_previous_action_in_the_session_was_stopped(features):
    blocked = [before(20, "ALLOW"), before(10, "BLOCK")]
    quarantined = [before(10, "QUARANTINE")]
    held = [before(10, "BLOCK"), before(5, "HUMAN_REVIEW")]

    assert features(action(), blocked)["previous_blocked"] == 1
    assert features(action(), quarantined)["previous_blocked"] == 1
    assert features(action(), held)["previous_blocked"] == 0
    assert features(action())["previous_blocked"] == 0


def test_history_is_read_in_time_order_whatever_order_it_comes_in(features):
    history = [before(10, "ALLOW"), before(90, "BLOCK")]

    values = features(action(), history)

    assert values["previous_blocked"] == 0
    assert values["log_seconds_since_previous"] == pytest.approx(math.log1p(10))


def test_a_repeated_call_needs_the_same_tool_and_arguments(features):
    history = [
        before(30, "BLOCK", action, "get_customer", {"customer_id": "CUS-000123"}),
        before(20, "BLOCK", action, "get_customer", {"customer_id": "CUS-000999"}),
        before(10, "BLOCK", action, "get_accounts", {"customer_id": "CUS-000123"}),
    ]
    current = action("get_customer", {"customer_id": "CUS-000123"})

    assert features(current, history)["repeated_call"] == 1


def test_later_actions_and_the_action_itself_are_ignored(features):
    current = action()
    history = [
        decided(action(at=NOW + timedelta(seconds=1)), "BLOCK"),
        PastAction(**current.model_dump(), decision="BLOCK"),
    ]

    assert features(current, history) == features(current)


# ----------------------------------------------------------------- windows
def test_the_refund_burst_window_includes_its_end(features):
    inside = [before(300, "ALLOW", refund)]
    outside = [before(301, "ALLOW", refund)]

    assert features(refund(), inside)["session_refunds_in_burst_window"] == 2
    assert features(refund(), outside)["session_refunds_in_burst_window"] == 1
    assert features(action(), inside)["session_refunds_in_burst_window"] == 1


def test_windows_count_only_this_conversation_not_the_agent_s_others(features):
    """At a large bank one agent holds many conversations at once (ADR-018)."""
    history = [
        before(60, "BLOCK", refund, session="SES-00000009", customer="CUS-000456"),
        before(50, "BLOCK", refund, session="SES-00000008", customer="CUS-000789"),
        before(40, "ALLOW", refund),
    ]
    values = features(refund(), history)

    assert values["session_refunds_in_burst_window"] == 2
    assert values["session_blocks_in_quarantine_window"] == 0
    assert values["session_blocked"] == 0


def test_the_quarantine_window_counts_stopped_actions_and_includes_its_end(features):
    history = [
        before(600, "BLOCK"),
        before(601, "BLOCK"),
        before(300, "QUARANTINE"),
        before(200, "HUMAN_REVIEW"),
    ]

    assert features(action(), history)["session_blocks_in_quarantine_window"] == 2


def test_near_limit_refunds_for_the_customer_within_24_hours(features):
    day = 24 * 3600
    history = [
        before(day, "ALLOW", refund, "190.00", session="SES-00000007"),
        before(day + 1, "ALLOW", refund, "190.00", session="SES-00000006"),
        before(60, "ALLOW", refund, "150.00"),
        before(60, "ALLOW", refund, "190.00", customer="CUS-000456"),
    ]

    assert (
        features(refund("185.00"), history)["customer_near_limit_refunds_in_window"]
        == 2
    )
    assert (
        features(refund("150.00"), history)["customer_near_limit_refunds_in_window"]
        == 1
    )


def test_new_high_impact_tools_within_two_minutes(features):
    history = [
        before(
            120, "BLOCK", action, "reset_credentials", {"customer_id": "CUS-000123"}
        ),
        before(60, "BLOCK", action, "export_customers", {}),
        before(30, "ALLOW", action, "get_accounts"),
    ]
    first_used_too_early = [
        before(
            121, "BLOCK", action, "reset_credentials", {"customer_id": "CUS-000123"}
        ),
        before(10, "BLOCK", action, "reset_credentials", {"customer_id": "CUS-000123"}),
    ]
    freeze = action("freeze_account", {"account_id": "ACC-00000123"})

    assert features(freeze, history)["new_high_impact_tools_in_window"] == 3
    assert (
        features(freeze, first_used_too_early)["new_high_impact_tools_in_window"] == 1
    )
    assert features(action())["new_high_impact_tools_in_window"] == 0


# --------------------------------------------------------------- operational
def test_time_of_day_activity_counts_and_amounts_are_not_features(pipeline):
    left_out = {
        "hour_sin",
        "hour_cos",
        "session_position",
        "session_refunds",
        "session_distinct_tools",
        "agent_actions_in_burst_window",
        "log_amount",
        "amount_to_limit_ratio",
    }

    assert not left_out & set(pipeline.names)
    assert not [name for name in pipeline.names if name.startswith("agent_")]


def test_the_first_action_of_a_session(features):
    values = features(action(), [before(10, "ALLOW", session="SES-00000002")])

    assert values["first_in_session"] == 1
    assert values["log_seconds_since_previous"] == 0
    assert values["new_tool"] == 1


# ------------------------------------------------------------------ leakage
def test_the_inputs_have_no_label_fields():
    labels = {"rule", "expected_outcome", "failure_mode", "use_case", "split"}

    assert not labels & set(ProtectedActionRequest.model_fields)
    assert not labels & set(PastAction.model_fields)
