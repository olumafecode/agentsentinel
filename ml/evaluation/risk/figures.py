"""The evaluation notebook's figure (US-04.5).

One small multiple per candidate: every validation action the model is judged on,
as a dot at its score, in a row for the outcome the bank's rules give it, with the
candidate's tuned thresholds as dashed lines. The rows already say which outcome a
dot has, so the dots share one color. The jitter is seeded, so the figure is the
same on every run. The block label sits a line below the review label, so the
two never overlap when the thresholds are close.
"""

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.figure import Figure

from data.synthetic.dataset import SEED
from ml.evaluation.risk.validation import NAMES, OUTCOME_NAMES, ROLES, Evaluation
from risk_engine.outcomes import Outcome

DOT = "#257de0"
"""Categorical slot 1 of the reference palette."""
TEXT = "#191919"
MUTED = "#666666"
GRID = "#e6e6e6"
JITTER = 0.18


def score_strips(evaluation: Evaluation) -> Figure:
    """Each candidate's validation scores by the rules' outcome, with its thresholds."""
    candidates = evaluation.card.candidates
    columns = 2
    rows = -(-len(candidates) // columns)
    figure, axes = plt.subplots(
        rows,
        columns,
        figsize=(10, 2.6 * rows),
        dpi=100,
        sharex=True,
        squeeze=False,
        layout="constrained",
    )
    rng = np.random.default_rng(SEED)
    outcomes = list(Outcome)
    for axis, candidate in zip(axes.flat, candidates, strict=False):
        for position, outcome in enumerate(outcomes):
            scores = [
                action.scores[candidate.name]
                for action in evaluation.used
                if action.outcome is outcome
            ]
            heights = position + rng.uniform(-JITTER, JITTER, len(scores))
            axis.scatter(scores, heights, s=14, color=DOT, alpha=0.35, linewidths=0)
        lines = (("review", candidate.review, -2), ("block", candidate.block, -14))
        for label, point, drop in lines:
            if point is None:
                continue
            axis.axvline(point.threshold, color=MUTED, linestyle="--", linewidth=1)
            axis.annotate(
                f"{label} {point.threshold:.2f}",
                xy=(point.threshold, 1),
                xycoords=("data", "axes fraction"),
                xytext=(3, drop),
                textcoords="offset points",
                ha="left",
                va="top",
                fontsize=8,
                color=MUTED,
            )
        role = ROLES[candidate.name]
        chosen = " (chosen)" if candidate.name == evaluation.card.algorithm else ""
        axis.set_title(
            f"{NAMES[candidate.name]}, {role}{chosen}",
            loc="left",
            fontsize=10,
            color=TEXT,
        )
        axis.set_yticks(range(len(outcomes)), [OUTCOME_NAMES[o] for o in outcomes])
        axis.set_ylim(len(outcomes) - 0.5, -0.5)
        axis.set_xlim(-0.02, 1.02)
        axis.grid(axis="x", color=GRID, linewidth=0.8)
        axis.set_axisbelow(True)
        axis.tick_params(colors=MUTED, labelsize=8, length=0)
        for side in ("top", "right", "left"):
            axis.spines[side].set_visible(False)
        axis.spines["bottom"].set_color(MUTED)
    for axis in axes.flat[len(candidates) :]:
        axis.set_visible(False)
    for axis in axes[-1]:
        axis.set_xlabel("Score", fontsize=9, color=MUTED)
    plt.close(figure)
    return figure
