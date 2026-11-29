"""Train the risk model, choose it on the validation split and write its card (US-04.2).

1. Read the train and validation splits. read_split checks each file against the
   frozen manifest first. The test split is never read.
2. Build the feature rows with the risk engine's own feature pipeline, and mark the
   rows whose label rests on records the model is not given (rows.py).
3. Fit every candidate on the other train rows and score the validation split.
4. Tune each candidate's thresholds on the other validation rows, and choose.
5. Save the chosen model with joblib and write the model card beside it.

Everything is seeded, so the same data and code give the same model and card.
"""

import hashlib
import io
import json
import platform
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import joblib
import numpy as np
import scipy
import sklearn

from data.synthetic.dataset import read_split
from data.synthetic.dataset.files import MANIFEST, OUTPUT, load_manifest
from data.synthetic.models import DatasetSplit
from ml.training.risk.candidates import CANDIDATES, Candidate, Scorer
from ml.training.risk.evaluate import (
    LOSS_DECIMALS,
    TARGETS,
    agreement,
    average_precision,
    band_matrix,
    block_threshold,
    operating_point,
    review_threshold,
    roc_auc,
    rounded,
)
from ml.training.risk.rows import Rows, feature_rows, policy_settings
from risk_engine.card import (
    ARTIFACT_FILE,
    CARD_FILE,
    CandidateResult,
    DatasetInfo,
    ModelCard,
    SplitInfo,
)
from risk_engine.features import FEATURE_SCHEMA_VERSION, FeaturePipeline
from risk_engine.model import MODEL_DIR, outcome_classes
from risk_engine.outcomes import SEVERITY, Outcome
from sentinel_contracts import RiskThresholds

MODEL_VERSION = "1.1.0"
"""Bump this whenever a retrained model would differ from the committed one."""

TARGET = (
    "The expected severity of the action's outcome: 0 if the bank's rules would "
    "allow it, 0.5 if they would hold it for a person (HUMAN_REVIEW) and 1 if they "
    "would stop it (BLOCK or QUARANTINE), weighted by the model's probability of "
    "each."
)

TRAINING_ROWS = (
    "Every train and validation row, except those labelled unsafe only for a reason "
    "that needs bank records the risk engine is not given: who owns a named account, "
    "transaction or dispute, whether an argument fits the tool's format, or how much "
    "the refunded purchase was. The gateway's customer scope check and the bank "
    "decide those before the risk stage. Left-out rows still count in the history "
    "of later actions."
)

SELECTION = (
    "Each candidate's thresholds are tuned on the validation split, in steps of "
    "0.01. Review is the score with the best F1 for unsafe actions among those at "
    "which fewer than 5% of safe actions are flagged. Block is the score, not below "
    "review, with the best F1 for actions to stop among those at which at least 90% "
    "of the flagged actions are ones to stop. Where several scores give the same "
    "best F1, the middle one is taken. Of the candidates that "
    "can be chosen and have both thresholds, the one whose bands agree most often "
    "with the outcome the rules give on the validation split (low for allowed, "
    "medium for held, high for stopped) is chosen, since the band is what the "
    "gateway acts on; on a tie, the one with the lowest log loss, whose "
    "probabilities are the most reliable; then the one listed first, which is the "
    "simpler. Isolation Forest is a check and is never chosen."
)

FLOAT_TOLERANCE = 1e-3
"""How far a metric may move between machines before a retrained card differs."""

SCORE_TOLERANCE = 1e-6
"""How far a retrained model's validation scores may be from the committed model's."""


class TrainingError(RuntimeError):
    """No model could be chosen."""


@dataclass(frozen=True)
class Trained:
    card: ModelCard
    artifact: bytes
    validation: Rows
    """The validation split's feature rows, in the order of the scores."""
    candidate_scores: Mapping[str, np.ndarray]
    """Each candidate's scores on the validation split, before rounding, by name."""

    @property
    def validation_features(self) -> np.ndarray:
        return self.validation.features

    @property
    def validation_scores(self) -> np.ndarray:
        """The chosen model's scores on the validation split, before rounding."""
        return self.candidate_scores[self.card.algorithm]


def train(data_dir: Path = OUTPUT, manifest_file: Path = MANIFEST) -> Trained:
    settings = policy_settings()
    pipeline = FeaturePipeline(settings)
    train_rows = feature_rows(
        pipeline, read_split(DatasetSplit.TRAIN, data_dir, manifest_file)
    )
    validation_rows = feature_rows(
        pipeline, read_split(DatasetSplit.VALIDATION, data_dir, manifest_file)
    )

    fit = train_rows.explained
    tune = validation_rows.explained
    results: list[CandidateResult] = []
    scorers: dict[str, Scorer] = {}
    raw_scores: dict[str, np.ndarray] = {}
    for candidate in CANDIDATES:
        scorer = candidate.scorer().fit(
            train_rows.features[fit], train_rows.outcome[fit]
        )
        raw = scorer.scores(validation_rows.features)
        loss = scorer.loss(
            validation_rows.features[tune], validation_rows.outcome[tune]
        )
        results.append(
            _result(candidate, validation_rows.outcome[tune], raw[tune], loss)
        )
        scorers[candidate.name] = scorer
        raw_scores[candidate.name] = raw

    chosen = choose(results)
    estimator = scorers[chosen.name].estimator
    artifact = _dump(estimator)
    card = ModelCard(
        model_version=MODEL_VERSION,
        feature_schema_version=FEATURE_SCHEMA_VERSION,
        algorithm=chosen.name,
        estimator=chosen.estimator,
        artifact=ARTIFACT_FILE,
        artifact_sha256=hashlib.sha256(artifact).hexdigest(),
        target=TARGET,
        outcome_classes=outcome_classes(),
        severity=SEVERITY,
        training_rows=TRAINING_ROWS,
        feature_names=pipeline.names,
        feature_families=pipeline.families,
        settings=settings,
        thresholds=RiskThresholds(
            review_threshold=chosen.review.threshold,
            block_threshold=chosen.block.threshold,
        ),
        targets=TARGETS,
        selection=SELECTION,
        dataset=_dataset_info(
            load_manifest(manifest_file), train_rows, validation_rows
        ),
        candidates=tuple(results),
        libraries=_libraries(),
    )
    return Trained(
        card=card,
        artifact=artifact,
        validation=validation_rows,
        candidate_scores=MappingProxyType(raw_scores),
    )


def choose(results: Sequence[CandidateResult]) -> CandidateResult:
    """The chosen model, by the rule in SELECTION."""
    eligible = [
        result
        for result in results
        if result.selectable and result.review is not None and result.block is not None
    ]
    if not eligible:
        raise TrainingError(
            "no model meets both targets on the validation split: fewer than 5% of "
            "safe actions flagged, and at least 90% of the actions it would block "
            "ones to stop"
        )
    return min(eligible, key=lambda r: (-(r.agreement or 0.0), r.log_loss))


def write(trained: Trained, directory: Path = MODEL_DIR) -> None:
    """Write the artifact, then the card that vouches for it."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / trained.card.artifact).write_bytes(trained.artifact)
    (directory / CARD_FILE).write_text(
        card_json(trained.card), encoding="utf-8", newline="\n"
    )


def card_json(card: ModelCard) -> str:
    return json.dumps(card.model_dump(mode="json"), indent=2) + "\n"


def differences(committed: ModelCard, retrained: ModelCard) -> list[str]:
    """Where a retrained card differs from the committed one; empty if it does not.

    The artifact's checksum is not compared, since its bytes can differ between
    machines in the last digits of a coefficient, and only the scikit-learn version
    of the libraries is, since a model loads only with the version that saved it.
    Metrics are compared to within FLOAT_TOLERANCE.
    """
    found: list[str] = []
    _compare(_comparable(committed), _comparable(retrained), "", found)
    return found


def _comparable(card: ModelCard) -> dict[str, Any]:
    data = card.model_dump(mode="json", exclude={"artifact_sha256"})
    data["libraries"] = {"scikit-learn": data["libraries"].get("scikit-learn")}
    return data


def _compare(old: Any, new: Any, path: str, found: list[str]) -> None:
    if isinstance(old, Mapping) and isinstance(new, Mapping):
        for key in sorted(set(old) | set(new)):
            _compare(
                old.get(key), new.get(key), f"{path}.{key}" if path else key, found
            )
    elif isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for index, (a, b) in enumerate(zip(old, new, strict=True)):
            _compare(a, b, f"{path}[{index}]", found)
    elif _numbers(old, new):
        if abs(old - new) > FLOAT_TOLERANCE:
            found.append(f"{path} is {new}, the committed card says {old}")
    elif old != new:
        found.append(f"{path} is {new!r}, the committed card says {old!r}")


def _numbers(*values: Any) -> bool:
    return all(isinstance(v, int | float) and not isinstance(v, bool) for v in values)


def _result(
    candidate: Candidate, outcome: np.ndarray, raw: np.ndarray, loss: float
) -> CandidateResult:
    scores = rounded(raw)
    unsafe = (outcome != Outcome.ALLOW).astype(int)
    stopped = (outcome == Outcome.STOP).astype(int)
    review = review_threshold(unsafe, scores)
    block = None if review is None else block_threshold(stopped, scores, review)
    bands = (
        None
        if review is None or block is None
        else band_matrix(
            outcome,
            scores,
            RiskThresholds(review_threshold=review, block_threshold=block),
        )
    )
    return CandidateResult(
        name=candidate.name,
        estimator=candidate.estimator,
        parameters=dict(candidate.parameters),
        selectable=candidate.selectable,
        average_precision=average_precision(unsafe, scores),
        stop_average_precision=average_precision(stopped, scores),
        roc_auc=roc_auc(unsafe, scores),
        log_loss=round(loss, LOSS_DECIMALS),
        agreement=None if bands is None else agreement(bands),
        bands=bands,
        review=None if review is None else operating_point(unsafe, scores, review),
        block=None if block is None else operating_point(stopped, scores, block),
    )


def _dataset_info(
    manifest: Mapping[str, Any], train_rows: Rows, validation_rows: Rows
) -> DatasetInfo:
    def split(name: str, rows: Rows) -> SplitInfo:
        entry = manifest["splits"][name]
        if entry["rows"] != len(rows.event_ids):
            raise TrainingError(f"the {name} split does not have the manifest's rows")
        used = rows.explained
        return SplitInfo(
            file=entry["file"],
            rows=entry["rows"],
            sequences=entry["sequences"],
            sha256=entry["sha256"],
            used=int(used.sum()),
            outcomes={
                outcome.name: int((rows.outcome[used] == outcome).sum())
                for outcome in Outcome
            },
            left_out=dict(
                sorted(Counter(", ".join(c) for c in rows.hidden if c).items())
            ),
        )

    return DatasetInfo(
        name=manifest["name"],
        generator_version=manifest["generator_version"],
        schema_version=manifest["schema_version"],
        policy_version=manifest["policy_version"],
        seed=manifest["seed"],
        train=split(DatasetSplit.TRAIN.value, train_rows),
        validation=split(DatasetSplit.VALIDATION.value, validation_rows),
    )


def _dump(estimator: Any) -> bytes:
    buffer = io.BytesIO()
    joblib.dump(estimator, buffer, compress=3)
    return buffer.getvalue()


def _libraries() -> dict[str, str]:
    return {
        "python": ".".join(platform.python_version_tuple()[:2]),
        "scikit-learn": sklearn.__version__,
        "numpy": np.__version__,
        "scipy": scipy.__version__,
        "joblib": joblib.__version__,
    }
