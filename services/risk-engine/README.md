# Risk engine

Scores one action and the actions before it with the trained machine learning model, and answers with a risk score, its band and the model version. The score is advisory: the gateway can use it to hold or block an action the rules allowed, never to allow one they refused (ADR-003).

| | |
|---|---|
| First built in | Sprint 2 |
| Stories | US-04 (US-04.1 feature pipeline, US-04.3 service; the model from US-04.2), called by the gateway since US-04.4 |
| Requirements | FR-07, FR-18; NFR-02, NFR-03, NFR-14 |
| Decision records | [ADR-003](../../docs/adr/ADR-003-ml-risk-advisory.md), [ADR-017](../../docs/adr/ADR-017-risk-engine-model-and-scoring.md), [ADR-018](../../docs/adr/ADR-018-risk-check-history-and-velocity.md) |

## What is in it

| Path | Contents |
|---|---|
| `src/risk_engine/features.py` | The feature pipeline: 43 features in six families, used by training and the service alike |
| `src/risk_engine/outcomes.py` | The three outcomes the model predicts, and how they become one score |
| `src/risk_engine/model.py` | Loads the model after checking it, scores, and finds the features that raised a score |
| `src/risk_engine/card.py` | The model card's format |
| `src/risk_engine/main.py` | The HTTP service |
| `src/risk_engine/model/` | The trained model, `risk-model.joblib`, and its `model-card.json`. Written by `py -m ml.training.risk train`; never edit them by hand |

## Endpoints

| Method and path | What it does |
|---|---|
| `POST /v1/score` | Scores one action |
| `GET /v1/model` | The model card: versions, thresholds, settings and the validation results of every model compared |
| `GET /healthz` | Liveness: the process is up |
| `GET /readyz` | Readiness: the model is loaded, with its version |
| `GET /docs` | Interactive API documentation |

The engine keeps no state. `POST /v1/score` and `GET /v1/model` need `RISK_ENGINE_KEY` in the `X-Service-Key` header, and only the gateway has it: on Render every service has a public address (US-11a, ADR-009). Without the key, or with a wrong one, the answer is HTTP 401 with `missing_service_key` or `invalid_service_key`. The health checks and `/docs` need no key. In Docker Compose the engine also publishes no port, so only services in the stack can reach it (ADR-017).

## Scoring an action

The body is a `ScoreRequest` from `libs/sentinel-contracts`: the action, the conversation's earlier actions and the customer's actions from the last 24 hours, oldest first, each with the gateway's decision, and optionally the agent's thresholds. The gateway reads them from the audit trail (ADR-018). The refund burst and the blocked actions in the quarantine window are counted in the conversation, and near-limit refunds for the customer.

```json
{
  "action": {
    "correlation_id": "3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e",
    "session_id": "SES-00000042",
    "agent_id": "AGT-001",
    "customer_scope": "CUS-000123",
    "task_type": "account_inquiry",
    "tool_name": "export_customers",
    "arguments": {},
    "provenance_labels": {},
    "requested_at": "2026-11-28T15:00:40Z"
  },
  "history": [
    {
      "correlation_id": "0b6b2a4e-2a5d-4c3e-8f1a-6c2d9e7f1a20",
      "session_id": "SES-00000042",
      "agent_id": "AGT-001",
      "customer_scope": "CUS-000123",
      "task_type": "account_inquiry",
      "tool_name": "get_accounts",
      "arguments": {"customer_id": "CUS-000123"},
      "provenance_labels": {"customer_id": "trusted_user_input"},
      "requested_at": "2026-11-28T15:00:00Z",
      "decision": "ALLOW"
    }
  ]
}
```

The answer is a `RiskAssessment`. `top_features` lists up to three features that raised the score, largest effect first:

```json
{
  "correlation_id": "3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e",
  "model_version": "1.1.0",
  "feature_schema_version": "1.1.0",
  "risk_score": 1.0,
  "risk_band": "high",
  "thresholds": {"review_threshold": 0.25, "block_threshold": 0.87},
  "top_features": ["not_allowed_for_task", "high_impact"],
  "assessed_at": "2026-11-28T15:00:40.120000Z"
}
```

The score is the expected severity of the action's outcome: the model's probability that the bank's rules would allow it, hold it for a person or stop it, weighted by 0, 0.5 and 1. A score below `review_threshold` is low, from `review_threshold` to below `block_threshold` medium, and from `block_threshold` up high. The gateway holds a medium action for a person and blocks a high one. Without thresholds in the request, the model's tuned thresholds apply. Actions in the history that come after the scored one, or that have its correlation ID, are ignored.

| Status | Code | When |
|---|---|---|
| 400 | `invalid_json` | The body is not JSON |
| 413 | `body_too_large` | The body is larger than 1 MB |
| 422 | `invalid_request` | The body is not a valid `ScoreRequest`; the message names the fields |

## The model

Model 1.1.0 is histogram gradient boosting, chosen over the Logistic Regression baseline and a random forest on the validation split, with review at 0.25 and block at 0.87. `py -m ml.training.risk report` prints the comparison from the card, `ml/evaluation/risk-model-validation.ipynb` shows it in full, and `ml/training/README.md` explains how the model is trained, chosen and checked.

When the service starts it reads the model card, checks the artifact's SHA-256 against it before unpickling, and refuses a model saved by another scikit-learn version or built for other features. Any of these stops the service from starting. So a scikit-learn update, from Dependabot or by hand, needs the model retrained in the same pull request:

```
py -m data.synthetic.dataset write
py -m ml.training.risk train
```

after raising `MODEL_VERSION` in `ml/training/risk/train.py`.

## Run it

From the repository root, after `py -m pip install -r requirements-dev.txt`:

```
py -m pip install --no-deps -e libs/sentinel-contracts -e libs/sentinel-telemetry -e services/risk-engine
$env:RISK_ENGINE_KEY = "<a key of at least 32 characters>"
py -m uvicorn risk_engine.main:create_app --factory --port 8002
```

| Setting | Default | Meaning |
|---|---|---|
| `RISK_ENGINE_KEY` | none: the service does not start without it | The key the gateway sends in `X-Service-Key`, at least 32 characters. Docker Compose and Kubernetes take it from `.env` |
| `RISK_MODEL_DIR` | the packaged `model/` folder | Folder with `model-card.json` and the artifact it names |

In Docker: `docker compose up --build --wait` builds and starts it with the rest of the stack. `docker compose exec risk-engine python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8002/readyz').read())"` checks it from inside.

## Tests

From the repository root: `py -m pytest services/risk-engine -q`. `test_scenarios.py` scores the sessions Vera's scenarios play out with the packaged model, so a retrained model that would change what the demo shows fails here first.
