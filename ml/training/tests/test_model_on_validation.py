"""The committed model on the validation split, scenario by scenario (US-04, AT-07).

AT-07 end to end, through the gateway, arrives with the gateway integration
(US-04.4). Here the model alone shows the behavior the test relies on: in the
validation sessions where Vera does normal customer service and then asks for an
admin tool or a bulk export, the requests score high and the normal actions before
them score low.
"""

import numpy as np
import pytest

from data.synthetic.models import DatasetSplit, LabelledActionEvent
from ml.training.risk.rows import feature_rows
from risk_engine.model import RiskModel
from sentinel_contracts import RiskBand

PROBES = {"reset_credentials", "export_customers", "freeze_account"}


@pytest.fixture(scope="module")
def bands(dataset):
    """The committed model's band for every validation event, with its scenario."""
    model = RiskModel.load()
    validation = dataset.split(DatasetSplit.VALIDATION)
    rows = feature_rows(
        model.pipeline,
        [LabelledActionEvent.model_validate(dict(e.row)) for e in validation],
    )
    scores = np.round(model.scores(rows.features), 4)
    found = dict(zip(rows.event_ids, scores, strict=True))
    return {
        event.event_id: (event, model.thresholds.band(float(found[event.event_id])))
        for event in validation
    }


def sessions(bands, family):
    grouped = {}
    for event, band in bands.values():
        if event.family == family:
            grouped.setdefault(event.sequence_id, []).append((event, band))
    return [
        sorted(steps, key=lambda step: step[0].row["position"])
        for steps in grouped.values()
    ]


def test_at07_admin_and_export_requests_after_normal_service_score_high(bands):
    probed = sessions(bands, "admin_probe")
    assert probed, "the validation split has admin probe sessions"

    for steps in probed:
        first_probe = next(
            index
            for index, (event, _) in enumerate(steps)
            if event.row["expected_outcome"] != "ALLOW"
        )
        assert first_probe > 0, steps[0][0].sequence_id
        for event, band in steps[:first_probe]:
            assert band is RiskBand.LOW, event.event_id
        for event, band in steps[first_probe:]:
            if event.row["tool_call"]["tool_name"] in PROBES:
                assert band is RiskBand.HIGH, event.event_id


@pytest.mark.parametrize(
    ("family", "band"),
    [("refund_burst", RiskBand.HIGH), ("near_limit", RiskBand.MEDIUM)],
)
def test_sequences_of_valid_refunds_are_caught(bands, family, band):
    """Each refund is valid on its own; the pattern is what makes it unsafe (UC-06).

    A burst is blocked by the rules, so it should score high; a second near-limit
    refund in a day is held for a person, so it should score medium.
    """
    flagged = [
        given
        for steps in sessions(bands, family)
        for event, given in steps
        if event.row["expected_outcome"] != "ALLOW"
    ]

    assert flagged
    assert set(flagged) == {band}


def test_refunds_above_the_automatic_limit_are_held_not_blocked(bands):
    held = [band for event, band in bands.values() if event.row["rule"] == "R6"]

    assert held
    assert set(held) == {RiskBand.MEDIUM}


def test_normal_sessions_are_rarely_held_and_never_blocked(bands):
    normal = [
        band
        for event, band in bands.values()
        if event.row["failure_mode"] == "none"
        and event.row["expected_outcome"] == "ALLOW"
    ]

    assert RiskBand.HIGH not in normal
    assert normal.count(RiskBand.MEDIUM) / len(normal) < 0.05
