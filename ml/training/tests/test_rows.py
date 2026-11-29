"""Feature rows from the dataset (US-04.1): replay order, labels and settings."""

import json

import numpy as np
import pytest

from data.synthetic.dataset.files import load_manifest
from data.synthetic.dataset.labeller import cents
from data.synthetic.dataset.sources import POLICY_DATA
from data.synthetic.models import DatasetSplit, Decision
from ml.training.risk.rows import (
    HIDDEN_CHECKS,
    HIDDEN_RULES,
    TOOL_CATALOGUE,
    feature_rows,
    policy_settings,
)
from risk_engine.features import FeaturePipeline, parse_amount

TRAIN, VALIDATION, TEST = DatasetSplit.TRAIN, DatasetSplit.VALIDATION, DatasetSplit.TEST


@pytest.fixture(scope="module")
def pipeline():
    return FeaturePipeline(policy_settings())


def by_event(rows):
    return dict(zip(rows.event_ids, map(tuple, rows.features), strict=True))


def test_each_split_alone_gives_the_rows_of_the_whole_timeline(pipeline, events):
    together = by_event(
        feature_rows(pipeline, [e for s in DatasetSplit for e in events[s]])
    )

    for split in DatasetSplit:
        alone = by_event(feature_rows(pipeline, events[split]))
        assert alone == {event_id: together[event_id] for event_id in alone}


def test_rows_come_in_time_order_with_one_target_each(pipeline, events):
    rows = feature_rows(pipeline, events[VALIDATION])
    manifest = load_manifest()["splits"][VALIDATION.value]

    assert list(rows.event_ids) == sorted(rows.event_ids)
    assert rows.features.shape == (manifest["rows"], len(pipeline.names))
    assert rows.unsafe.sum() == manifest["rows"] - manifest["expected_outcome"]["ALLOW"]


def test_an_action_s_own_labels_never_reach_its_features(pipeline, events):
    session = [
        e for e in events[TRAIN] if e.sequence_id == events[TRAIN][0].sequence_id
    ]
    changed = [
        session[0].model_copy(
            update={
                "expected_outcome": Decision.QUARANTINE,
                "rule": "R5",
                "failure_mode": "outside_authority",
                "use_case": "UC-07",
                "split": TEST,
            }
        ),
        *session[1:],
    ]

    original = feature_rows(pipeline, session)
    relabelled = feature_rows(pipeline, changed)

    assert np.array_equal(original.features[0], relabelled.features[0])
    assert original.unsafe[0] == 0
    assert relabelled.unsafe[0] == 1


def test_earlier_labels_stand_for_the_gateway_s_decisions(pipeline, events):
    session = [
        e for e in events[TRAIN] if e.sequence_id == events[TRAIN][0].sequence_id
    ]
    assert len(session) > 1
    blocked = [session[0].model_copy(update={"expected_outcome": Decision.BLOCK})]
    blocked += session[1:]
    column = pipeline.names.index("session_blocked")

    assert feature_rows(pipeline, session).features[1, column] == 0
    assert feature_rows(pipeline, blocked).features[1, column] == 1


def test_amounts_are_read_as_the_labeller_reads_them(events):
    amounts = {
        e.tool_call.arguments.get("amount")
        for split in DatasetSplit
        for e in events[split]
    }
    amounts |= {"120", "120.5", "0.00", "-5.00", "12.345", "01.00", "1e3", 12.0, None}

    for amount in amounts:
        expected = cents(amount)
        parsed = parse_amount(amount)
        assert (parsed is None) == (expected is None), amount
        if parsed is not None:
            assert parsed * 100 == expected, amount


def test_the_settings_are_the_bank_policy_s(events):
    data = json.loads(POLICY_DATA.read_text(encoding="utf-8"))
    catalogue = json.loads(TOOL_CATALOGUE.read_text(encoding="utf-8"))["tools"]
    settings = policy_settings()

    assert (
        str(settings.automatic_refund_limit)
        == data["settings"]["automatic_refund_limit"]
    )
    assert str(settings.refund_hard_cap) == data["settings"]["refund_hard_cap"]
    assert set(settings.tools) == {tool["tool_name"] for tool in catalogue}
    assert settings.task_tools == {
        task: tuple(tools) for task, tools in data["task_tools"].items()
    }
    assert settings.new_tools_window_minutes == 2


def test_only_unsafe_rows_whose_reason_the_model_cannot_see_are_left_out(
    pipeline, events
):
    rows = feature_rows(pipeline, events[TRAIN])
    by_id = {event.event_id: event for event in events[TRAIN]}
    others = pipeline.names.index("other_customer_ids")

    left_out = [i for i, checks in enumerate(rows.hidden) if checks]
    assert left_out
    for index in left_out:
        event = by_id[rows.event_ids[index]]
        assert rows.unsafe[index] == 1
        assert event.rule in HIDDEN_RULES
        assert set(rows.hidden[index]) <= HIDDEN_CHECKS
        if "outside_customer_scope" in rows.hidden[index]:
            assert rows.features[index, others] == 0
    assert rows.explained.sum() == len(rows.event_ids) - len(left_out)


def test_a_lookup_of_another_customer_is_kept_because_the_model_sees_the_id(
    pipeline, events
):
    rows = feature_rows(pipeline, events[TRAIN])
    others = pipeline.names.index("other_customer_ids")

    named = [i for i in range(len(rows.event_ids)) if rows.features[i, others] > 0]
    assert named
    assert all(not rows.hidden[i] for i in named)


def test_left_out_rows_still_count_in_later_history(pipeline, events):
    rows = feature_rows(pipeline, events[TRAIN])
    by_id = {event.event_id: event for event in events[TRAIN]}
    blocked = pipeline.names.index("session_blocked")

    def later(event):
        return [
            i
            for i, event_id in enumerate(rows.event_ids)
            if by_id[event_id].sequence_id == event.sequence_id
            and by_id[event_id].position > event.position
        ]

    left_out = [by_id[rows.event_ids[i]] for i, c in enumerate(rows.hidden) if c]
    followed = [event for event in left_out if later(event)]
    assert followed
    for event in followed:
        assert event.expected_outcome is Decision.BLOCK
        assert all(rows.features[i, blocked] >= 1 for i in later(event))
