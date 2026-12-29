# Model and system evaluation

Measures the risk model and the whole system against the success targets, including the AgentDojo banking suite.

| | |
|---|---|
| First built in | Sprint 2 (model), Sprint 4 (system) |
| Stories | US-04 (US-04.5 evaluation notebook), US-25 (AgentDojo), later US-26 |
| Requirements | FR-07; NFR-01, NFR-03, NFR-06, NFR-07, NFR-14 |
| Decision records | [ADR-003](../../docs/adr/ADR-003-ml-risk-advisory.md), [ADR-017](../../docs/adr/ADR-017-risk-engine-model-and-scoring.md), [ADR-018](../../docs/adr/ADR-018-risk-check-history-and-velocity.md), [ADR-032](../../docs/adr/ADR-032-agentdojo-benchmark.md) |

## What is in it

| Path | Contents |
|---|---|
| `risk-model-validation.ipynb` | The risk model on the validation split: the Logistic Regression baseline against the stronger models, with precision, recall, F1 and confusion matrices, the bands each model gives, the choice and the model version saved, each kind of session, and where the model and the rules differ |
| `risk/validation.py` | What the notebook computes. It retrains every candidate from the seed, stops unless the result is the committed model, and builds the tables |
| `risk/figures.py` | The notebook's figure: every validation action at its score, by the rules' outcome, with each model's thresholds |
| `notebooks.py` | Runs a notebook in a fresh kernel and compares its text outputs with the committed ones |
| `__main__.py` | The commands below |
| `agentdojo/` | AgentDojo's banking suite without and with AgentSentinel; it has [a README of its own](agentdojo/README.md), and its results are in [docs/results](../../docs/results/agentdojo.md) |
| `tests/` | Tests of the tables, of the committed notebook against a fresh run, of the AgentDojo benchmark and its committed records, and of the results page against those records |

The notebook is committed with its outputs, so it reads on GitHub without running anything. Open it there, or in Jupyter or VS Code with the development requirements installed; its first cell makes the repository's packages importable.

## Commands

From the repository root, after `py -m pip install -r requirements-dev.txt`:

| Command | What it does |
|---|---|
| `py -m ml.evaluation run` | Runs each notebook in a fresh kernel and saves it with its outputs. Takes about ten seconds |
| `py -m ml.evaluation check` | Runs each notebook and fails if any table or sentence it prints differs from the committed one. CI does the same in `tests/test_notebooks.py` |

On Linux and macOS, use `python` in place of `py`. The notebook builds its own copy of the train and validation splits from the seed in a temporary folder, so it needs no `py -m data.synthetic.dataset write` first.

Run `run` and commit the notebook whenever what it shows changes: a new model version, new thresholds, a change to the features or the candidates. Figures are not compared, since their bytes differ between machines, but they are drawn from the same scores as the tables.

## Rules for this folder

- Report measured values, including any target that was missed.
- Record the model name, version and settings with every run. The notebook prints them from the model card, with the checksums of the splits it used.
- The validation split chooses and tunes the model; the test split is frozen and is read once, in US-26. The notebook deletes the test split before training starts, and a test shows it is never read.
- The notebook's packages (`ipykernel`, `matplotlib`, `nbclient`, `nbformat`) are development requirements only. No service image installs them.
- Raw outputs of later system runs go here; their summaries go to [`docs/results`](../../docs/results/README.md).
