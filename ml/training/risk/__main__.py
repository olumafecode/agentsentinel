"""Train, check or report on the risk model (US-04.2). From the repository root:

    py -m data.synthetic.dataset write   once: write the split files from the seed
    py -m ml.training.risk train         train, choose, and write the model and card
    py -m ml.training.risk check         retrain in memory; compare with the committed
    py -m ml.training.risk report        print the validation results from the card

train writes services/risk-engine/src/risk_engine/model/. It refuses to replace a
committed model of the same version with a different one, so a changed model always
gets a new MODEL_VERSION in ml/training/risk/train.py.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from pydantic import ValidationError

from data.synthetic.dataset import DatasetMismatch
from data.synthetic.dataset.files import OUTPUT
from ml.training.risk.train import (
    MODEL_VERSION,
    TrainingError,
    differences,
    train,
    write,
)
from risk_engine.card import CARD_FILE, ModelCard, OperatingPoint
from risk_engine.model import MODEL_DIR, ModelError, RiskModel

SCORE_TOLERANCE = 1e-6

REPORT_HEADER = (
    "| Model | Band agreement | Average precision, unsafe | Average precision, stop "
    "| Log loss | At review (unsafe): threshold, precision, recall, F1, FPR, "
    "TN/FP/FN/TP | At block (stop): same |"
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ml.training.risk")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("train", "train and write the model and its card"),
        ("check", "retrain in memory and compare with the committed model"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--data", type=Path, default=OUTPUT, help="split files")
        command.add_argument(
            "--model", type=Path, default=MODEL_DIR, help="model folder"
        )
    report = commands.add_parser("report", help="print the validation results")
    report.add_argument("--model", type=Path, default=MODEL_DIR, help="model folder")
    args = parser.parse_args(argv)

    try:
        if args.command == "train":
            return _train(args.data, args.model)
        if args.command == "check":
            return _check(args.data, args.model)
        print(_report(_card(args.model)))
        return 0
    except FileNotFoundError as exc:
        print(
            f"{exc.filename} does not exist. Write the split files first with "
            "'py -m data.synthetic.dataset write'.",
            file=sys.stderr,
        )
    except (DatasetMismatch, TrainingError, ModelError) as exc:
        print(exc, file=sys.stderr)
    return 1


def _train(data: Path, model: Path) -> int:
    trained = train(data)
    if _committed_version(model) == MODEL_VERSION:
        try:
            committed = _card(model)
        except ValidationError:
            found = ["the committed card is in an older format"]
        else:
            found = differences(committed, trained.card)
        if found:
            print(
                f"Model {MODEL_VERSION} is already committed and the retrained one "
                f"differs ({'; '.join(found[:5])}). Bump MODEL_VERSION in "
                "ml/training/risk/train.py to record a new model.",
                file=sys.stderr,
            )
            return 1
        print(f"Model {MODEL_VERSION} is up to date; nothing was written.")
        return 0
    write(trained, model)
    print(f"Wrote model {MODEL_VERSION} to {model}")
    print(_report(trained.card))
    return 0


def _check(data: Path, model: Path) -> int:
    trained = train(data)
    found = differences(_card(model), trained.card)
    committed = RiskModel.load(model)
    gap = float(
        np.max(
            np.abs(
                committed.scores(trained.validation_features)
                - trained.validation_scores
            )
        )
    )
    if gap > SCORE_TOLERANCE:
        found.append(f"validation scores differ from the committed model's by {gap}")
    if found:
        print("The committed model is not what training gives:", file=sys.stderr)
        for line in found:
            print(f"  {line}", file=sys.stderr)
        return 1
    print(
        f"Model {committed.card.model_version} matches what training gives "
        f"(largest score difference {gap:.1e})."
    )
    return 0


def _committed_version(model: Path) -> str | None:
    """The version of the committed model, read without checking the card's format,
    since a card written by an earlier version of this code may lack newer fields."""
    try:
        card = json.loads((model / CARD_FILE).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    return card.get("model_version") if isinstance(card, dict) else None


def _card(model: Path) -> ModelCard:
    return ModelCard.model_validate_json((model / CARD_FILE).read_bytes())


def _report(card: ModelCard) -> str:
    """The validation results as a Markdown table, for the README and pull requests."""
    heading = (
        f"Model {card.model_version}: {card.algorithm}, review threshold "
        f"{card.thresholds.review_threshold}, block threshold "
        f"{card.thresholds.block_threshold}"
    )
    lines = [heading, "", REPORT_HEADER, "|---|---|---|---|---|---|---|"]
    for result in card.candidates:
        name = result.name + (" (chosen)" if result.name == card.algorithm else "")
        if not result.selectable:
            name += " (check only)"
        agreement = "none" if result.agreement is None else f"{result.agreement:.4f}"
        lines.append(
            f"| {name} | {agreement} | {result.average_precision:.4f} | "
            f"{result.stop_average_precision:.4f} | {result.log_loss:.6f} | "
            f"{_point(result.review)} | {_point(result.block)} |"
        )
    return "\n".join(lines)


def _point(point: OperatingPoint | None) -> str:
    if point is None:
        return "none meets the target"
    matrix = point.confusion_matrix
    return (
        f"{point.threshold:.2f}, {point.precision:.4f}, {point.recall:.4f}, "
        f"{point.f1:.4f}, {point.false_positive_rate:.4f}, {matrix.true_negatives}/"
        f"{matrix.false_positives}/{matrix.false_negatives}/{matrix.true_positives}"
    )


if __name__ == "__main__":
    sys.exit(main())
