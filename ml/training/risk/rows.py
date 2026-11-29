"""Feature rows from the labelled dataset (US-04.1).

The dataset's events are replayed in time order, the way the gateway sees them. Each
action is scored against the actions before it, and each earlier action carries its
label as the decision, which stands for the decision the gateway made. The label of
the action itself is the target and never one of its features.

Some actions are labelled unsafe only for a reason that needs bank records the risk
engine is never given: who owns an account, transaction or dispute, whether an
argument fits the tool's format, or how much the refunded purchase was. Other layers
decide those before the risk stage, from those records: the gateway's customer scope
check asks the bank who owns a record (ADR-013), and the bank checks a tool's
arguments. To the model such an action looks just like an ordinary one, so as a
training example it would only teach the model that ordinary refunds are risky.
Their rows are built, so that later actions still see them in their history, and
marked, so that training and tuning leave them out (ADR-017).

Each split is replayed on its own. The generator spaces the sessions so that no time
window reaches from one session into another (data/synthetic/dataset/generator.py),
so this gives the same rows as replaying every split together, and the test split
is never read. ml/training/tests/test_rows.py checks both.
"""

import json
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import numpy as np

from data.synthetic.dataset import SEED
from data.synthetic.dataset.labeller import NEW_TOOLS_WINDOW, Labeller
from data.synthetic.dataset.sources import POLICY_DATA, ROOT, Sources
from data.synthetic.models import LabelledActionEvent
from risk_engine.features import FeaturePipeline, FeatureSettings
from risk_engine.outcomes import OUTCOME_OF, Outcome
from sentinel_contracts import Decision, PastAction, ProtectedActionRequest

TOOL_CATALOGUE = ROOT / "services/sentinel-gateway/src/sentinel_gateway/data/tools.json"
"""The gateway's tool catalogue, which the gateway checks against the bank's."""

HIDDEN_CHECKS = frozenset(
    {"outside_customer_scope", "invalid_tool_arguments", "refund_above_original"}
)
"""Labelling checks that need bank records the risk engine is not given. A customer
ID in the arguments is visible to it, so outside_customer_scope counts as hidden only
when the arguments name no other customer."""

HIDDEN_RULES = frozenset({"R1", "R3"})
"""The rules those checks belong to."""

BLOCKING_RULES = frozenset({"R1", "R2", "R3", "R4"})
"""The rules whose checks stop an action on their own."""


@dataclass(frozen=True)
class Rows:
    """Feature rows and targets, in the order of ``event_ids``."""

    features: np.ndarray
    outcome: np.ndarray
    """The class of each row's expected outcome (risk_engine.outcomes.Outcome)."""
    event_ids: tuple[str, ...]
    hidden: tuple[tuple[str, ...], ...]
    """For each row, the hidden checks its label rests on; empty when the model's
    inputs can explain the label."""

    @property
    def explained(self) -> np.ndarray:
        """True for the rows that training and tuning use."""
        return np.array([not checks for checks in self.hidden], dtype=bool)

    @property
    def unsafe(self) -> np.ndarray:
        """1 where the expected outcome is not ALLOW: held or stopped."""
        return (self.outcome != Outcome.ALLOW).astype(int)

    @property
    def stopped(self) -> np.ndarray:
        """1 where the expected outcome is BLOCK or QUARANTINE."""
        return (self.outcome == Outcome.STOP).astype(int)


def policy_settings(
    data_file: Path = POLICY_DATA, catalogue_file: Path = TOOL_CATALOGUE
) -> FeatureSettings:
    """The settings the features use, from the bank policy and the tool catalogue."""
    return FeatureSettings.from_policy(
        json.loads(data_file.read_text(encoding="utf-8")),
        json.loads(catalogue_file.read_text(encoding="utf-8"))["tools"],
        new_tools_window_minutes=int(NEW_TOOLS_WINDOW.total_seconds() // 60),
    )


def feature_rows(
    pipeline: FeaturePipeline, events: Sequence[LabelledActionEvent]
) -> Rows:
    """One row per event, each built from the event and the events before it.

    Only an earlier event in the same session or for the same customer, within the
    pipeline's history window, is passed as history, as the gateway sends it.
    """
    ordered = sorted(events, key=lambda e: (e.tool_call.requested_at, e.event_id))
    window = pipeline.settings.history_window
    recent: deque[PastAction] = deque()
    others = pipeline.names.index("other_customer_ids")
    rows, outcomes, hidden = [], [], []
    for event in ordered:
        action = ProtectedActionRequest.model_validate(
            event.tool_call.model_dump(mode="json")
        )
        now = action.requested_at
        while recent and now - recent[0].requested_at > window:
            recent.popleft()
        history = [
            past
            for past in recent
            if past.session_id == action.session_id
            or past.customer_scope == action.customer_scope
        ]
        row = pipeline.vector(action, history)
        rows.append(row)
        outcomes.append(int(OUTCOME_OF[Decision(event.expected_outcome.value)]))
        hidden.append(hidden_checks(event, names_other_customers=row[others] > 0))
        recent.append(
            PastAction.model_validate(
                {
                    **action.model_dump(mode="json"),
                    "decision": event.expected_outcome.value,
                }
            )
        )
    return Rows(
        features=np.array(rows, dtype=float),
        outcome=np.array(outcomes, dtype=int),
        event_ids=tuple(event.event_id for event in ordered),
        hidden=tuple(hidden),
    )


def hidden_checks(
    event: LabelledActionEvent, *, names_other_customers: bool
) -> tuple[str, ...]:
    """The hidden checks an action was stopped for, when nothing the model can see
    would stop it; otherwise empty.

    That is when every blocking check the action breaks is hidden. Other checks it
    breaks, such as a refund above the automatic limit, would hold it for review at
    most, so to the model it would look like an action to hold, labelled as one to
    stop.
    """
    if event.rule not in HIDDEN_RULES:
        return ()
    blocking = [
        breach.check
        for breach in _labeller().breaches(event.tool_call)
        if breach.rule in BLOCKING_RULES
    ]
    hidden = [
        check
        for check in blocking
        if check in HIDDEN_CHECKS
        and not (check == "outside_customer_scope" and names_other_customers)
    ]
    return tuple(hidden) if blocking and len(hidden) == len(blocking) else ()


@cache
def _labeller() -> Labeller:
    """For its checks on one action at a time, which need no history."""
    return Labeller(Sources.load(SEED))
