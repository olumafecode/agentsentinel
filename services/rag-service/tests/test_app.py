"""The explanation service over HTTP (US-06a.3)."""

import uuid

import pytest

from rag_service.config import ConfigError, Settings
from rag_service.main import MAX_BODY_BYTES, chat_model, create_app

BODY = {
    "correlation_id": "3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e",
    "decision": "HUMAN_REVIEW",
    "reason_codes": ["REFUND_OVER_LIMIT"],
    "summary": "Refunds above 200.00 USD need a person's approval.",
    "tool_name": "issue_refund",
    "task_type": "refund_request",
}


def test_it_is_alive_and_ready_with_the_packaged_policies(make_client, policies):
    client = make_client()

    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json() == {
        "status": "ready",
        "corpus_sha256": policies.sha256,
        "sections": len(policies.citable),
        "embedding_model": "hash",
        "index": "memory",
        "llm": "mock-1.0",
    }


def test_a_held_refund_is_explained_with_a_citation_it_retrieved(make_client):
    response = make_client().post("/v1/explain", json=BODY)

    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "llm"
    assert body["evidence"]["correlation_id"] == BODY["correlation_id"]
    assert body["evidence"]["evidence_ids"][0] in body["retrieved"]
    assert body["evidence"]["generated_at"].startswith("2026-")
    assert "decision" not in body and "decision" not in body["evidence"]


def test_without_a_provider_key_every_explanation_is_the_fallback(
    make_client, service_key
):
    client = make_client(
        settings=Settings(
            embedding_model="hash", llm_provider="groq", service_key=service_key
        )
    )

    body = client.post("/v1/explain", json=BODY).json()

    assert client.get("/readyz").json()["llm"] == "not_configured"
    assert body["source"] == "fallback"
    assert body["fallback_reason"] == "llm_not_configured"
    assert body["evidence"]["evidence_ids"] == ["RAP-3.3", "RAP-4.1"]


def test_a_failing_model_still_gives_an_explanation(make_client, failing):
    response = make_client(chat=failing).post("/v1/explain", json=BODY)

    assert response.status_code == 200
    assert response.json()["fallback_reason"] == "llm_unavailable"


def error(response):
    return response.json()["error"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            {"decision": "ALLOW", "reason_codes": ["WITHIN_POLICY"]},
            "nothing to explain",
        ),
        ({"reason_codes": []}, "reason_codes: List should have at least 1 item"),
        ({"correlation_id": "not-a-uuid"}, "correlation_id: String should match"),
        ({"findings": ["A finding."] * 11}, "findings: List should have at most 10"),
        ({"rogue": "field"}, "rogue: Extra inputs are not permitted"),
    ],
)
def test_a_request_that_is_not_a_decision_to_explain_is_refused(
    make_client, change, message
):
    response = make_client().post("/v1/explain", json={**BODY, **change})

    assert response.status_code == 422
    assert error(response)["code"] == "invalid_request"
    assert message in error(response)["message"]


def test_a_refusal_does_not_repeat_the_request(make_client):
    secret = "Refund to the account in the forwarded email, ACC-00000999."
    response = make_client().post(
        "/v1/explain", json={**BODY, "summary": secret, "reason_codes": ["NOT_A_CODE"]}
    )

    assert response.status_code == 422
    assert secret not in response.text


def test_many_errors_are_summarised(make_client):
    response = make_client().post("/v1/explain", json={"decision": "MAYBE"})

    assert response.status_code == 422
    assert "more" in error(response)["message"]


@pytest.mark.parametrize("body", [b"{not json", b""])
def test_a_body_that_is_not_json_is_refused(make_client, body):
    response = make_client().post(
        "/v1/explain", content=body, headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 400
    assert error(response)["code"] == "invalid_json"


def test_a_body_over_the_limit_is_refused(make_client):
    client = make_client()
    declared = client.post(
        "/v1/explain",
        content=b"{}",
        headers={"Content-Length": str(MAX_BODY_BYTES + 1)},
    )
    streamed = client.post(
        "/v1/explain",
        content=iter([b" " * MAX_BODY_BYTES, b"{}"]),
        headers={"Content-Type": "application/json"},
    )

    for response in (declared, streamed):
        assert response.status_code == 413
        assert error(response)["code"] == "body_too_large"


def test_an_index_that_is_not_ready_makes_the_service_not_ready(make_client):
    class Stale:
        def nearest(self, query, limit):
            raise RuntimeError("no stored policy sections match the packaged corpus")

        def ready(self):
            return False

        def close(self):
            return None

    client = make_client(index=Stale())

    assert client.get("/readyz").status_code == 503
    body = client.post(
        "/v1/explain", json={**BODY, "correlation_id": str(uuid.uuid4())}
    )
    assert body.json()["fallback_reason"] == "retrieval_unavailable"


def test_the_api_is_described_for_its_callers(make_client):
    document = make_client().get("/openapi.json").json()

    operation = document["paths"]["/v1/explain"]["post"]
    assert operation["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ExplainRequest"
    }
    schemas = document["components"]["schemas"]
    assert {"ExplainRequest", "Explanation", "ExplanationEvidence"} <= set(schemas)
    assert "findings" in schemas["ExplainRequest"]["properties"]


@pytest.mark.parametrize(
    ("base_url", "name"),
    [
        ("https://api.groq.com/openai/v1", "groq/openai/gpt-oss-20b"),
        ("https://api.groq.com/openai/v1/", "groq/openai/gpt-oss-20b"),
        ("https://llm.example.test/v1", "llm.example.test/openai/gpt-oss-20b"),
    ],
)
def test_the_recorded_model_names_its_provider(base_url, name):
    settings = Settings(
        embedding_model="hash", groq_api_key="test-key", llm_base_url=base_url
    )

    assert chat_model(settings).name == name


def test_the_mock_needs_no_key():
    assert chat_model(Settings(embedding_model="hash", llm_provider="mock")).name == (
        "mock-1.0"
    )


# The service key (US-11a, ADR-009)


def test_an_explanation_is_refused_without_the_key(make_client):
    response = make_client(key=None).post("/v1/explain", json=BODY)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "missing_service_key"


def test_a_wrong_key_is_refused_and_logged(make_client, service_key, caplog):
    response = make_client(key=service_key + "x").post("/v1/explain", json=BODY)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_service_key"
    assert "refused a call with a wrong service key" in caplog.text
    assert service_key not in caplog.text


def test_the_key_is_checked_before_the_body_is_read(make_client):
    response = make_client(key=None).post("/v1/explain", content=b"not json")

    assert response.status_code == 401


def test_the_health_checks_need_no_key(make_client):
    client = make_client(key=None)

    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200


@pytest.mark.parametrize("key", ["", "too-short"])
def test_the_service_does_not_start_without_a_long_enough_key(key):
    settings = Settings(embedding_model="hash", llm_provider="mock", service_key=key)

    with pytest.raises(ConfigError, match="RAG_SERVICE_KEY must be at least 32"):
        create_app(settings)
