# Model training

Trains the risk engine's model on the labelled synthetic dataset, chooses it on the validation split and writes the model card.

| | |
|---|---|
| First built in | Sprint 2 |
| Stories | US-04 (US-04.1 feature rows, US-04.2 training), on the dataset from US-21 |
| Requirements | FR-07; NFR-08, NFR-14 |
| Decision records | [ADR-003](../../docs/adr/ADR-003-ml-risk-advisory.md), [ADR-017](../../docs/adr/ADR-017-risk-engine-model-and-scoring.md) |

## What is in it

| Path | Contents |
|---|---|
| `risk/rows.py` | Replays the dataset in time order and builds one feature row per action with the risk engine's own pipeline. Marks the rows whose label the model has no input for |
| `risk/candidates.py` | The models compared: Logistic Regression (baseline), histogram gradient boosting, a random forest, and Isolation Forest as a check |
| `risk/evaluate.py` | Validation metrics and the threshold rules |
| `risk/train.py` | Trains every candidate, chooses one, saves it and writes the card. `MODEL_VERSION` is here |
| `risk/__main__.py` | The commands below |
| `tests/` | Tests of the rows, the tuning, the commands, and the committed model against what training gives |

The dataset generator, the labelling code and the dataset card are in `data/synthetic/dataset` (US-21). The feature pipeline itself is in `services/risk-engine/src/risk_engine/features.py`, so the service computes exactly what the model learned from.

## Commands

From the repository root, after the one-time setup in `data/synthetic/dataset/README.md` and `py -m pip install --no-deps -e services/risk-engine`:

| Command | What it does |
|---|---|
| `py -m data.synthetic.dataset write` | Writes the split files from the seed. Training reads them |
| `py -m ml.training.risk train` | Trains, chooses and writes the model and its card to `services/risk-engine/src/risk_engine/model/`. Refuses to replace a committed model of the same version with a different one |
| `py -m ml.training.risk check` | Retrains in memory and compares with the committed model. CI does the same in `tests/test_train.py` |
| `py -m ml.training.risk report` | Prints the validation results from the card as a Markdown table |

On Linux and macOS, use `python` in place of `py`.

## How the model is trained

1. **Rows.** The train and validation splits are read with `read_split`, which checks each file against the frozen manifest. The test split is never read. Each action is scored against the actions before it, and each earlier action carries its label as the gateway's decision. The target is "unsafe": an expected outcome other than ALLOW.
2. **Rows left out.** An action labelled unsafe only for a reason that needs bank records the risk engine is never given (who owns a named account, transaction or dispute, whether an argument fits the tool's format, how much the refunded purchase was) looks like an ordinary one to the model. The gateway and the bank decide those before the risk stage. Their rows still count in the history of later actions, but training and tuning leave them out. The card records how many, and why.
3. **Candidates.** Each is fitted on the train split and scores the validation split.
4. **Thresholds**, per candidate, on the validation split, in steps of 0.01. Review: the lowest score at which fewer than 5% of safe actions are flagged. Block: the score, not below review, with the best F1 among those at which at least 90% of flagged actions are unsafe; where several give the same best F1, the middle one.
5. **Choice.** The highest average precision on validation; on a tie, the lowest log loss; then the simpler. Isolation Forest is never chosen.
6. **Output.** The chosen model is saved with joblib, and `model-card.json` records its SHA-256, the versions, the features and policy settings, the thresholds, the dataset checksums, and every candidate's validation results.

Everything is seeded, so the same data and code give the same model and card. On Python 3.12 the artifact is byte for byte the same on every run; on another Python version the pickle's bytes differ but the predictions do not.

## Results for model 1.0.0

On the validation rows the model can explain (523 of 526), from `py -m ml.training.risk report`:

| Model | Average precision | ROC AUC | At review: threshold, precision, recall, F1, FPR, TN/FP/FN/TP | At block: same |
|---|---|---|---|---|
| logistic_regression | 1.0000 | 1.0000 | 0.03, 0.9450, 1.0000, 0.9717, 0.0379, 305/12/0/206 | 0.45, 1.0000, 1.0000, 1.0000, 0.0000, 317/0/0/206 |
| hist_gradient_boosting (chosen) | 1.0000 | 1.0000 | 0.01, 1.0000, 1.0000, 1.0000, 0.0000, 317/0/0/206 | 0.50, 1.0000, 1.0000, 1.0000, 0.0000, 317/0/0/206 |
| random_forest | 1.0000 | 1.0000 | 0.07, 0.9364, 1.0000, 0.9671, 0.0442, 303/14/0/206 | 0.46, 1.0000, 1.0000, 1.0000, 0.0000, 317/0/0/206 |
| isolation_forest (check only) | 0.8093 | 0.8903 | 0.95, 0.8544, 0.4272, 0.5696, 0.0473, 302/15/118/88 | none meets the target |

The three classifiers separate the validation split perfectly, and gradient boosting is chosen for the lowest log loss. That says more about the dataset than about the model: the labels come from rules, and on the rows it can explain the model learns them back. Isolation Forest, which never sees a label, catches well under half of the unsafe actions at a 5% false positive rate, so the supervised models earn their place. The evaluation notebook (US-04.5) and the held-out scenarios (US-25, US-26) test the model further.

## When to retrain

- The bank policy's settings or the tool catalogue change. `tests/test_train.py` fails until the model is retrained.
- scikit-learn is upgraded. The risk engine refuses a model saved by another version.
- The features, the candidates or the tuning change.

In each case raise `MODEL_VERSION` in `risk/train.py`, run `train`, and commit the new `risk-model.joblib` and `model-card.json` with the change.

## Rules for this folder

- Labels follow `data/synthetic/labelling-rules.md` and are never model inputs.
- The test split is frozen and is not read here. It is used once, in US-26.
- Thresholds and the choice of model come from the validation split only (ADR-003).
