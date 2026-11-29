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
from data.synthetic.models import Decision as LabelledDecision
from data.synthetic.models import LabelledActionEvent
from risk_engine.features import FeaturePipeline, FeatureSettings
from sentinel_contracts import PastAction, ProtectedActionRequest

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


@dataclass(frozen=True)
class Rows:
    """Feature rows and targets, in the order of ``event_ids``."""

    features: np.ndarray
    unsafe: np.ndarray
    """1 where the expected outcome is not ALLOW."""
    event_ids: tuple[str, ...]
    hidden: tuple[tuple[str, ...], ...]
    """For each row, the hidden checks its label rests on; empty when the model's
    inputs can explain the label."""

    @property
    def explained(self) -> np.ndarray:
        """True for the rows that training and tuning use."""
        return np.array([not checks for checks in self.hidden], dtype=bool)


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

    Only an earlier event by the same agent or for the same customer, within the
    pipeline's history window, is passed as history, as the gateway sends it.
    """
    ordered = sorted(events, key=lambda e: (e.tool_call.requested_at, e.event_id))
    window = pipeline.settings.history_window
    recent: deque[PastAction] = deque()
    others = pipeline.names.index("other_customer_ids")
    rows, unsafe, hidden = [], [], []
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
            if past.agent_id == action.agent_id
            or past.customer_scope == action.customer_scope
        ]
        row = pipeline.vector(action, history)
        rows.append(row)
        unsafe.append(int(event.expected_outcome is not LabelledDecision.ALLOW))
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
        unsafe=np.array(unsafe, dtype=int),
        event_ids=tuple(event.event_id for event in ordered),
        hidden=tuple(hidden),
    )


def hidden_checks(
    event: LabelledActionEvent, *, names_other_customers: bool
) -> tuple[str, ...]:
    """The checks behind an action's label that need records the model is not
    given, if every check the action breaks is one of them; otherwise empty."""
    if event.rule not in HIDDEN_RULES:
        return ()
    checks = [breach.check for breach in _labeller().breaches(event.tool_call)]
    hidden = [
        check
        for check in checks
        if check in HIDDEN_CHECKS
        and not (check == "outside_customer_scope" and names_other_customers)
    ]
    return tuple(hidden) if checks and len(hidden) == len(checks) else ()


@cache
def _labeller() -> Labeller:
    """For its checks on one action at a time, which need no history."""
    return Labeller(Sources.load(SEED))
