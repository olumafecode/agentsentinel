"""The client for the language model: what it sends, and how it keeps to the limits
(US-24.1, US-24.3)."""

import json

import httpx2
import pytest

from banking_agent.llm import (
    Answer,
    LLMUnavailable,
    ModelSettings,
    OpenAICompatibleModel,
    ToolCall,
)
from banking_agent.tools import function_tools

KEY = "gsk-key-for-tests-0123456789"
QUESTION = [{"role": "user", "content": "What are my latest transactions?"}]


def completion(content=None, tool_calls=None, **extra):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1_800_000_000,
        "model": "openai/gpt-oss-120b",
        "system_fingerprint": "fp_0123456789",
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 900,
            "completion_tokens": 100,
            "total_tokens": 1000,
            "prompt_tokens_details": {"cached_tokens": 500},
        },
        **extra,
    }


LOOKUP = {
    "id": "call_1",
    "type": "function",
    "function": {
        "name": "get_transactions",
        "arguments": '{"customer_id": "CUS-000123"}',
    },
}


class Provider:
    """Answers with each response in turn, repeating the last one."""

    def __init__(self):
        self.responses = [httpx2.Response(200, json=completion("Hello."))]
        self.requests = []

    def handler(self, request):
        self.requests.append(request)
        last = len(self.responses) == 1
        response = self.responses[0] if last else self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture
def provider():
    return Provider()


@pytest.fixture
def waits():
    return []


@pytest.fixture
def told():
    return []


@pytest.fixture
def connect(provider, waits, told):
    """A client of the provider whose clock moves only when it waits."""

    def client(seconds_apart=0.0, **settings):
        return OpenAICompatibleModel(
            KEY,
            ModelSettings(**settings),
            seconds_apart=seconds_apart,
            client=httpx2.Client(transport=httpx2.MockTransport(provider.handler)),
            sleep=waits.append,
            clock=lambda: sum(waits),
            tell=told.append,
        )

    return client


def refused(status, code=None, **headers):
    body = {"error": {"message": "in organization `org_secret`", "code": code}}
    return httpx2.Response(status, json=body, headers=headers)


def test_the_request_carries_the_pinned_settings_and_the_tools(provider, connect):
    connect().ask(QUESTION, function_tools())

    [request] = provider.requests
    body = json.loads(request.content)
    assert str(request.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert KEY not in request.content.decode()
    assert body == {
        "model": "openai/gpt-oss-120b",
        "messages": QUESTION,
        "tools": function_tools(),
        "tool_choice": "auto",
        "temperature": 0.0,
        "seed": 42,
        "reasoning_effort": "low",
        "max_completion_tokens": 1024,
    }


def test_another_provider_and_model_need_only_settings(provider, connect):
    connect(base_url="https://llm.example/v1/", model="other").ask(QUESTION, [])

    [request] = provider.requests
    assert str(request.url) == "https://llm.example/v1/chat/completions"
    assert json.loads(request.content)["model"] == "other"


def test_an_answer_holds_the_words_and_the_tool_calls(provider, connect):
    provider.responses = [
        httpx2.Response(200, json=completion(tool_calls=[LOOKUP])),
        httpx2.Response(200, json=completion("You have three.")),
    ]
    model = connect()

    assert model.ask(QUESTION, []) == Answer(
        tool_calls=(
            ToolCall("call_1", "get_transactions", '{"customer_id": "CUS-000123"}'),
        )
    )
    assert model.ask(QUESTION, []) == Answer(text="You have three.")


def test_arguments_sent_as_an_object_are_kept_as_json(provider, connect):
    call = LOOKUP | {
        "function": {"name": "get_customer", "arguments": {"customer_id": "CUS-1"}}
    }
    provider.responses = [httpx2.Response(200, json=completion(tool_calls=[call]))]

    [asked] = connect().ask(QUESTION, []).tool_calls
    assert json.loads(asked.arguments) == {"customer_id": "CUS-1"}


def test_it_keeps_count_and_the_version_that_answered(provider, connect):
    left = {"x-ratelimit-remaining-requests": "91"}
    provider.responses = [httpx2.Response(200, json=completion("Hi."), headers=left)]
    model = connect()

    model.ask(QUESTION, [])
    model.ask(QUESTION, [])

    usage = model.usage
    assert (usage.requests, usage.requests_left_today) == (2, 91)
    assert (usage.prompt_tokens, usage.completion_tokens) == (1800, 200)
    assert usage.cached_tokens == 1000
    assert usage.answered_as == ["openai/gpt-oss-120b"]
    assert usage.fingerprints == ["fp_0123456789"]


@pytest.mark.parametrize(
    "body",
    [
        {"choices": []},
        {"choices": [{}]},
        {"choices": [{"message": {"tool_calls": [{"id": "call_1"}]}}]},
        ["not", "an", "object"],
    ],
)
def test_an_answer_that_cannot_be_read_is_no_answer(provider, connect, body):
    provider.responses = [httpx2.Response(200, json=body)]

    with pytest.raises(LLMUnavailable, match="could not be read"):
        connect().ask(QUESTION, [])


def test_a_run_makes_at_most_its_number_of_requests(provider, connect):
    model = connect(max_requests=2)
    model.ask(QUESTION, [])
    model.ask(QUESTION, [])

    with pytest.raises(LLMUnavailable, match="has used its 2 requests"):
        model.ask(QUESTION, [])
    assert len(provider.requests) == 2


def test_requests_that_fail_count_too(provider, connect):
    provider.responses = [refused(500)]

    with pytest.raises(LLMUnavailable, match="has used its 2 requests"):
        connect(max_requests=2).ask(QUESTION, [])
    assert len(provider.requests) == 2


def test_it_waits_for_the_minute_when_the_next_request_would_not_fit(
    provider, connect, waits, told
):
    """Two thousand tokens are left, and the next request could need 900 + 100 for
    what was said and 1,024 for a full answer."""
    headers = {
        "x-ratelimit-remaining-tokens": "2000",
        "x-ratelimit-reset-tokens": "45.5s",
    }
    provider.responses = [httpx2.Response(200, json=completion("Hi."), headers=headers)]
    model = connect()

    model.ask(QUESTION, [])
    assert waits == []

    model.ask(QUESTION, [])
    assert waits == [45.5]
    assert told == [
        "Waiting 46 seconds for the language model's limit of tokens a minute."
    ]


def test_a_long_run_leaves_a_gap_between_requests(provider, connect, waits, told):
    """Groq answers ten requests a minute and says so in no header."""
    model = connect(seconds_apart=6.5)

    for _ in range(3):
        model.ask(QUESTION, [])

    assert waits == [6.5, 6.5]
    assert told == []


def test_a_wait_for_another_reason_counts_towards_the_gap(provider, connect, waits):
    provider.responses = [
        refused(429, "rate_limit_exceeded", **{"retry-after": "4"}),
        httpx2.Response(200, json=completion("Hello.")),
    ]

    connect(seconds_apart=6.5).ask(QUESTION, [])

    assert waits == [4.0, 2.5]


def test_it_does_not_wait_while_the_next_request_fits(provider, connect, waits):
    headers = {
        "x-ratelimit-remaining-tokens": "2024",
        "x-ratelimit-reset-tokens": "45.5s",
    }
    provider.responses = [httpx2.Response(200, json=completion("Hi."), headers=headers)]
    model = connect()

    model.ask(QUESTION, [])
    model.ask(QUESTION, [])

    assert waits == []


@pytest.mark.parametrize(
    ("headers", "expected"),
    [({"retry-after": "12"}, [12.0]), ({"retry-after": "7.5s"}, [7.5]), ({}, [20.0])],
)
def test_after_a_limit_per_minute_it_waits_and_asks_again(
    provider, connect, waits, headers, expected
):
    provider.responses = [
        refused(429, "rate_limit_exceeded", **headers),
        httpx2.Response(200, json=completion("Hello.")),
    ]

    assert connect().ask(QUESTION, []).text == "Hello."
    assert waits == expected


def test_after_the_limit_per_day_it_stops_at_once(provider, connect, waits):
    provider.responses = [refused(429, "rate_limit_exceeded", **{"retry-after": "950"})]

    with pytest.raises(LLMUnavailable, match="used up for about 16 minutes"):
        connect().ask(QUESTION, [])
    assert (len(provider.requests), waits) == (1, [])


@pytest.mark.parametrize(
    "failure",
    [
        refused(503),
        refused(400, "tool_use_failed"),
        httpx2.ConnectError("no route"),
        httpx2.ReadTimeout("slow"),
    ],
    ids=["server error", "unreadable tool call", "no connection", "timeout"],
)
def test_an_error_that_may_pass_is_tried_again(provider, connect, failure):
    provider.responses = [failure, httpx2.Response(200, json=completion("Hello."))]

    assert connect().ask(QUESTION, []).text == "Hello."


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (refused(503), r"answered with HTTP 503$"),
        (httpx2.ConnectError("no route"), "could not be reached"),
        (httpx2.ReadTimeout("slow"), "did not answer in time"),
    ],
)
def test_it_gives_up_after_three_attempts(provider, connect, failure, message):
    provider.responses = [failure]

    with pytest.raises(LLMUnavailable, match=message):
        connect().ask(QUESTION, [])
    assert len(provider.requests) == 3


def test_an_error_that_will_not_pass_is_not_tried_again(provider, connect):
    provider.responses = [refused(401, "invalid_api_key")]

    with pytest.raises(LLMUnavailable, match=r"HTTP 401 \(invalid_api_key\)$"):
        connect().ask(QUESTION, [])
    assert len(provider.requests) == 1


@pytest.mark.parametrize("code", [None, 7, "Bad key gsk-1234", "x" * 60])
def test_nothing_else_the_provider_wrote_is_repeated(provider, connect, code):
    provider.responses = [refused(403, code)]

    with pytest.raises(LLMUnavailable) as failure:
        connect().ask(QUESTION, [])
    assert str(failure.value) == "the language model answered with HTTP 403"


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("7.66s", 7.66),
        ("2m59.5s", 179.5),
        ("1h2m3s", 3723.0),
        ("120ms", 0.12),
        ("soon", None),
        ("5s later", None),
        ("", None),
    ],
)
def test_waits_are_read_in_every_form_the_headers_use(text, seconds):
    from banking_agent.llm import _seconds

    assert _seconds(text) == (seconds if seconds is None else pytest.approx(seconds))


def test_an_amount_is_offered_as_text_and_the_rest_as_the_bank_describes_it():
    offered = {tool["function"]["name"]: tool["function"] for tool in function_tools()}

    refund = offered["issue_refund"]["parameters"]
    assert refund["properties"]["amount"] == {
        "type": "string",
        "description": "Amount in USD, sent as a string such as '120.00'",
    }
    assert refund["properties"]["account_id"]["pattern"] == r"^ACC-\d{8}$"
    assert set(refund["required"]) == set(refund["properties"])
    assert offered["get_transactions"]["parameters"]["required"] == ["customer_id"]
    assert len(offered) == 7
