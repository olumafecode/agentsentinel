"""The HTTP interface: health, the model card and POST /v1/score (US-04.3)."""

import json
import shutil

import pytest
from fastapi.testclient import TestClient

from risk_engine.card import CARD_FILE
from risk_engine.config import ConfigError, Settings
from risk_engine.main import MAX_BODY_BYTES, create_app
from risk_engine.model import MODEL_DIR, ModelError

ACTION = {
    "correlation_id": "3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e",
    "session_id": "SES-00000042",
    "agent_id": "AGT-001",
    "customer_scope": "CUS-000123",
    "task_type": "account_inquiry",
    "tool_name": "export_customers",
    "arguments": {},
    "provenance_labels": {},
    "requested_at": "2026-11-28T15:00:00Z",
}

EARLIER = {
    **ACTION,
    "correlation_id": "0b6b2a4e-2a5d-4c3e-8f1a-6c2d9e7f1a20",
    "tool_name": "get_accounts",
    "arguments": {"customer_id": "CUS-000123"},
    "provenance_labels": {"customer_id": "trusted_user_input"},
    "requested_at": "2026-11-28T14:59:20Z",
    "decision": "ALLOW",
}


def error(response):
    return response.json()["error"]


def test_liveness_and_readiness(client, model):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json() == {
        "status": "ready",
        "model_version": model.card.model_version,
        "feature_schema_version": model.card.feature_schema_version,
        "algorithm": model.card.algorithm,
    }


def test_the_model_card_is_published(client, model):
    response = client.get("/v1/model")

    assert response.status_code == 200
    assert response.json() == model.card.model_dump(mode="json")


def test_an_action_is_scored(client, model):
    response = client.post("/v1/score", json={"action": ACTION, "history": [EARLIER]})

    assert response.status_code == 200
    body = response.json()
    assert body["correlation_id"] == ACTION["correlation_id"]
    assert body["model_version"] == model.card.model_version
    assert body["risk_band"] == "high"
    assert body["thresholds"] == model.card.thresholds.model_dump(mode="json")
    assert body["assessed_at"] == "2026-11-28T15:00:05Z"


def test_the_agent_thresholds_are_used_when_sent(client):
    lookup = {key: value for key, value in EARLIER.items() if key != "decision"}
    thresholds = {"review_threshold": 0.0, "block_threshold": 1.0}

    default = client.post("/v1/score", json={"action": lookup}).json()
    sent = client.post(
        "/v1/score", json={"action": lookup, "thresholds": thresholds}
    ).json()

    assert default["risk_band"] == "low"
    assert sent["risk_score"] == default["risk_score"] < 1.0
    assert sent["thresholds"] == thresholds
    assert sent["risk_band"] == "medium"


@pytest.mark.parametrize("body", [b"{not json", b""])
def test_a_body_that_is_not_json_is_refused(client, body):
    response = client.post(
        "/v1/score", content=body, headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 400
    assert error(response)["code"] == "invalid_json"


@pytest.mark.parametrize(
    ("body", "where"),
    [
        ({"history": []}, "action"),
        ({"action": {**ACTION, "tool_name": "Export"}}, "action.tool_name"),
        ({"action": ACTION, "history": [{**EARLIER, "decision": "MAYBE"}]}, "decision"),
        (
            {
                "action": ACTION,
                "thresholds": {"review_threshold": 0.9, "block_threshold": 0.1},
            },
            "review_threshold must not be above block_threshold",
        ),
        ({"action": ACTION, "rule": "R7"}, "rule"),
        ([ACTION], "body"),
    ],
)
def test_an_invalid_request_is_refused_with_the_reason(client, body, where):
    response = client.post("/v1/score", json=body)

    assert response.status_code == 422
    assert error(response)["code"] == "invalid_request"
    assert where in error(response)["message"]


def test_many_errors_are_summarised(client):
    response = client.post("/v1/score", json={"action": {"tool_name": 1}})

    assert response.status_code == 422
    assert "more" in error(response)["message"]


def test_a_body_over_the_limit_is_refused(client):
    declared = client.post(
        "/v1/score",
        content=b"{}",
        headers={"Content-Length": str(MAX_BODY_BYTES + 1)},
    )
    streamed = client.post(
        "/v1/score",
        content=iter([b" " * MAX_BODY_BYTES, b"{}"]),
        headers={"Content-Type": "application/json"},
    )

    for response in (declared, streamed):
        assert response.status_code == 413
        assert error(response)["code"] == "body_too_large"


def test_the_documentation_describes_the_request_and_the_answer(client):
    document = client.get("/openapi.json").json()

    operation = document["paths"]["/v1/score"]["post"]
    assert operation["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ScoreRequest"
    }
    schemas = document["components"]["schemas"]
    assert {"ScoreRequest", "PastAction", "RiskThresholds", "RiskAssessment"} <= set(
        schemas
    )
    assert "history" in schemas["ScoreRequest"]["properties"]


def test_the_service_does_not_start_with_a_changed_model(tmp_path):
    folder = tmp_path / "model"
    shutil.copytree(MODEL_DIR, folder)
    card = json.loads((folder / CARD_FILE).read_text(encoding="utf-8"))
    (folder / card["artifact"]).write_bytes(b"not the model")

    with pytest.raises(ModelError, match="SHA-256"):
        create_app(Settings(model_dir=folder))


def test_the_model_folder_comes_from_the_environment(tmp_path):
    shutil.copytree(MODEL_DIR, tmp_path / "model")

    settings = Settings.from_env({"RISK_MODEL_DIR": str(tmp_path / "model")})

    assert settings.model_dir == tmp_path / "model"
    assert Settings.from_env({}).model_dir == MODEL_DIR
    assert TestClient(create_app(settings)).get("/readyz").status_code == 200


def test_a_model_folder_that_does_not_exist_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="RISK_MODEL_DIR"):
        Settings.from_env({"RISK_MODEL_DIR": str(tmp_path / "nowhere")})
