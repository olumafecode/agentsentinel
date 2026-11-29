# Model training

Trains the risk engine's model on the labelled synthetic dataset, chooses it on the validation split and writes the model card.

| | |
|---|---|
| First built in | Sprint 2 |
| Stories | US-04 (US-04.1 feature rows, US-04.2 training, US-04.4 model 1.1.0), on the dataset from US-21 |
| Requirements | FR-07; NFR-08, NFR-14 |
| Decision records | [ADR-003](../../docs/adr/ADR-003-ml-risk-advisory.md), [ADR-017](../../docs/adr/ADR-017-risk-engine-model-and-scoring.md), [ADR-018](../../docs/adr/ADR-018-risk-check-history-and-velocity.md) |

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

1. **Rows.** The train and validation splits are read with `read_split`, which checks each file against the frozen manifest. The test split is never read. Each action is scored against the earlier actions in its session and the customer's, as the gateway sends them, and each earlier action carries its label as the gateway's decision. The target has three levels, from the expected outcome: allow (ALLOW), review (HUMAN_REVIEW) and stop (BLOCK or QUARANTINE). A model's score is the expected severity, its probability of each level weighted by 0, 0.5 and 1.
2. **Rows left out.** An action blocked only for a reason that needs bank records the risk engine is never given (who owns a named account, transaction or dispute, whether an argument fits the tool's format, how much the refunded purchase was) looks like an ordinary one to the model. A row is left out when every rule that blocks it is of that kind, unless the arguments name another customer, which the model can see. The gateway and the bank decide those before the risk stage. Their rows still count in the history of later actions, but training and tuning leave them out. The card records how many, and why.
3. **Candidates.** Each is fitted on the train split and scores the validation split.
4. **Thresholds**, per candidate, on the validation split, in steps of 0.01. Review: the score with the best F1 for unsafe actions among those at which fewer than 5% of safe actions are flagged. Block: the score, not below review, with the best F1 for actions to stop among those at which at least 90% of the flagged actions are ones to stop. Where several scores give the same best F1, the middle one.
5. **Choice.** The highest band agreement on validation, that is how often the band matches the outcome (low for allowed, medium for held, high for stopped); on a tie, the lowest log loss; then the one listed first, which is the simpler. Isolation Forest is never chosen.
6. **Output.** The chosen model is saved with joblib, and `model-card.json` records its SHA-256, the versions, the features and policy settings, the thresholds, the dataset checksums, and every candidate's validation results.

Everything is seeded, so the same data and code give the same model and card. On Python 3.12 the artifact is byte for byte the same on every run; on another Python version the pickle's bytes differ but the predictions do not.

## Results for model 1.1.0

On the validation rows the model can explain (516 of 526: 317 allowed, 58 held, 141 stopped), from `py -m ml.training.risk report`:

| Model | Band agreement | Average precision, unsafe | Average precision, stop | Log loss | At review (unsafe): threshold, precision, recall, F1, FPR, TN/FP/FN/TP | At block (stop): same |
|---|---|---|---|---|---|---|
| logistic_regression | 1.0000 | 1.0000 | 1.0000 | 0.007119 | 0.32, 1.0000, 1.0000, 1.0000, 0.0000, 317/0/0/199 | 0.67, 1.0000, 1.0000, 1.0000, 0.0000, 375/0/0/141 |
| hist_gradient_boosting (chosen) | 1.0000 | 1.0000 | 1.0000 | 0.002566 | 0.25, 1.0000, 1.0000, 1.0000, 0.0000, 317/0/0/199 | 0.87, 1.0000, 1.0000, 1.0000, 0.0000, 375/0/0/141 |
| random_forest | 0.9981 | 1.0000 | 1.0000 | 0.035735 | 0.43, 0.9950, 1.0000, 0.9975, 0.0032, 316/1/0/199 | 0.56, 1.0000, 1.0000, 1.0000, 0.0000, 375/0/0/141 |
| isolation_forest (check only) | none | 0.7452 | 0.7211 | 0.725601 | 0.95, 0.8077, 0.3166, 0.4549, 0.0473, 302/15/136/63 | none meets the target |

Logistic Regression and gradient boosting put every validation action in the band its outcome calls for, and gradient boosting is chosen for the lower log loss. That says more about the dataset than about the model: the labels come from rules, and on the rows it can explain the model learns them back. Isolation Forest, which never sees a label, catches under a third of the unsafe actions at a 5% false positive rate, so the supervised models earn their place. The evaluation notebook, `ml/evaluation/risk-model-validation.ipynb` (US-04.5), shows each model's bands, each kind of session and where the model and the rules differ. The held-out scenarios (US-25, US-26) test the model further.

## When to retrain

- A bank policy setting the model reads (the `settings` in its card: the refund limits, the sequence windows and the tools each task allows) or the tool catalogue changes. `tests/test_train.py` fails until the model is retrained. The velocity limits are not among them.
- scikit-learn is upgraded. The risk engine refuses a model saved by another version.
- The features, the candidates or the tuning change.

In each case raise `MODEL_VERSION` in `risk/train.py`, run `train`, and commit the new `risk-model.joblib` and `model-card.json` with the change. Then run `py -m ml.evaluation run` and commit the notebook it rewrites; its test fails until you do.

## Rules for this folder

- Labels follow `data/synthetic/labelling-rules.md` and are never model inputs.
- The test split is frozen and is not read here. It is used once, in US-26.
- Thresholds and the choice of model come from the validation split only (ADR-003).
