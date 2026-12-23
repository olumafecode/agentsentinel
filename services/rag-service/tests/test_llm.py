"""The language model adapter (US-06a.3, ADR-007). No test calls a provider."""

import json

import httpx2
import pytest

from rag_service.llm import (
    GROQ_BASE_URL,
    GROQ_MODEL,
    MOCK_MODEL,
    LLMUnavailable,
    MockChat,
    OpenAICompatibleChat,
)


def completion(content, finish_reason="stop"):
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 1_795_000_000,
        "model": GROQ_MODEL,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def groq(handler, **options):
    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    return OpenAICompatibleChat(api_key="test-key", http_client=client, **options)


def test_it_asks_groq_for_a_repeatable_answer_without_the_reasoning_text():
    sent = []

    def answer(request):
        sent.append(request)
        return httpx2.Response(
            200, json=completion("The refund was blocked [RAP-5.1].")
        )

    text = groq(answer).complete("the rules", "the decision")

    assert text == "The refund was blocked [RAP-5.1]."
    (request,) = sent
    assert str(request.url) == f"{GROQ_BASE_URL}/chat/completions"
    assert request.headers["Authorization"] == "Bearer test-key"
    body = json.loads(request.content)
    assert body["model"] == GROQ_MODEL
    assert body["messages"] == [
        {"role": "system", "content": "the rules"},
        {"role": "user", "content": "the decision"},
    ]
    assert body["temperature"] == 0
    assert body["seed"] == 42
    assert body["max_completion_tokens"] == 1024
    assert body["reasoning_effort"] == "low"
    assert body["include_reasoning"] is False


def test_another_provider_needs_only_settings():
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json=completion("Blocked [AAP-3.4]."))

    model = groq(
        answer,
        base_url="https://llm.example.test/v1",
        model="other-model",
        provider="other",
        reasoning_effort="",
    )
    model.complete("rules", "decision")

    assert model.name == "other/other-model"
    assert "reasoning_effort" not in sent[0]
    assert "include_reasoning" not in sent[0]


@pytest.mark.parametrize(
    ("handler", "message"),
    [
        (
            lambda request: httpx2.Response(500, json={"error": {"message": "down"}}),
            "request failed",
        ),
        (
            lambda request: httpx2.Response(
                401, json={"error": {"message": "bad key"}}
            ),
            "request failed",
        ),
        (
            lambda request: httpx2.Response(200, json=completion("", "length")),
            "no text",
        ),
        (
            lambda request: httpx2.Response(
                200, json={**completion("x"), "choices": []}
            ),
            "no choices",
        ),
    ],
    ids=["server error", "bad key", "empty reply", "no choices"],
)
def test_an_answer_it_cannot_use_is_unavailable(handler, message):
    with pytest.raises(LLMUnavailable, match=message):
        groq(handler).complete("rules", "decision")


def test_a_rate_limited_request_is_not_retried():
    sent = []

    def busy(request):
        sent.append(request)
        return httpx2.Response(
            429,
            headers={"retry-after": "30"},
            json={"error": {"message": "rate limit reached"}},
        )

    with pytest.raises(LLMUnavailable, match="request failed"):
        groq(busy).complete("rules", "decision")
    assert len(sent) == 1


def test_a_request_that_cannot_reach_the_provider_is_unavailable():
    def unreachable(request):
        raise httpx2.ConnectError("refused")

    with pytest.raises(LLMUnavailable, match="request failed"):
        groq(unreachable).complete("rules", "decision")


def test_the_mock_explains_from_the_prompt():
    prompt = (
        "Decision: BLOCK\nDecision in words: blocked\n"
        "The gateway's reason: Refunds above 5000.00 USD are never allowed.\n\n"
        "Policy excerpts:\n\n[RAP-3.4] Refund Authorization Policy\nThe hard cap.\n"
        "\n[RAP-3.3] Refund Authorization Policy\nApproval."
    )

    assert MockChat().complete("rules", prompt) == (
        "The action was blocked. Refunds above 5000.00 USD are never allowed. "
        "This is set out in the bank's policy [RAP-3.4]."
    )
    assert MockChat.name == MOCK_MODEL


def test_the_mock_needs_an_excerpt_to_cite():
    prompt = "Decision in words: blocked\nThe gateway's reason: Blocked.\n"

    with pytest.raises(LLMUnavailable, match="no policy excerpts"):
        MockChat().complete("rules", prompt)
