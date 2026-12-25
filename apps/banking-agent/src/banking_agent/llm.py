"""The language model behind one small interface, for live mode (US-24.1, ADR-007, ADR-030).

- OpenAICompatibleModel calls any chat API that works like OpenAI's and supports tool
  calls. By default that is Groq with openai/gpt-oss-120b. Only this module handles the
  provider's key.
- MockModel plays back fixed answers, with no network, for the tests.

Every setting that can change an answer is in ModelSettings, which is stored with the
results of a run (US-24.2). A run may make only so many requests and each request may
take only so long (US-24.3). Groq's free plan answers 100 requests a day and 8,000
tokens a minute for one model, so the client reads how much is left from the response
headers and waits for the minute to pass instead of running into the limit.
"""

import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx2

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_MODEL = "openai/gpt-oss-120b"

ATTEMPTS = 3
"""How often one question is sent when the answer is an error that may pass."""
RETRY_SECONDS = 2.0
RATE_LIMIT_SECONDS = 20.0
"""How long to wait after HTTP 429 when the provider does not say."""
PATIENCE_SECONDS = 90.0
"""The longest single wait. A limit per minute is over by then; one per day is not."""

_DURATION = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_UNITS = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}


class LLMUnavailable(RuntimeError):
    """The language model gave no usable answer. The message never holds the key or
    the provider's own text, which can name the account."""


@dataclass(frozen=True)
class ModelSettings:
    """What decides an answer, and what a run may use. Pinned, and stored with the
    results of every live run; the key is not part of it."""

    base_url: str = GROQ_BASE_URL
    model: str = GROQ_MODEL
    temperature: float = 0.0
    seed: int = 42
    reasoning_effort: str = "low"
    max_tokens: int = 1024
    """Per answer, with the reasoning a gpt-oss model does before it answers."""
    timeout_seconds: float = 30.0
    max_requests: int = 30
    """Per run: at most a third of Groq's 100 free requests a day."""


@dataclass(frozen=True)
class ToolCall:
    """A tool call as the model wrote it. ``arguments`` is JSON text, unchecked."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class Answer:
    """What the model said: words for the customer, tool calls, or both."""

    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()


@dataclass
class Usage:
    """What the model used, and how the provider named what answered."""

    requests: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    answered_as: list[str] = field(default_factory=list)
    """The model names in the answers. More than one means the provider switched."""
    fingerprints: list[str] = field(default_factory=list)
    """The provider's own version of the model and its setup, when it gives one."""
    requests_left_today: int | None = None


Message = dict[str, Any]
Tool = Mapping[str, Any]


class ChatModel(Protocol):
    settings: ModelSettings
    usage: Usage

    def ask(self, messages: Sequence[Message], tools: Sequence[Tool]) -> Answer:
        """The model's next step in this conversation, or LLMUnavailable."""
        ...


class OpenAICompatibleModel:
    def __init__(
        self,
        api_key: str,
        settings: ModelSettings | None = None,
        *,
        seconds_apart: float = 0.0,
        client: httpx2.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        tell: Callable[[str], None] = lambda line: None,
    ) -> None:
        """``tell`` gets a line for the person running Vera before a long wait.

        ``seconds_apart`` keeps a long run to a limit of requests a minute, which no
        response header gives. A short one can leave it at 0 and wait when it is told."""
        self.settings = settings or ModelSettings()
        self.usage = Usage()
        self._url = self.settings.base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._owns_client = client is None
        self._client = client or httpx2.Client(
            timeout=httpx2.Timeout(self.settings.timeout_seconds)
        )
        self._sleep = sleep
        self._clock = clock
        self._tell = tell
        self._seconds_apart = seconds_apart
        self._next_turn = 0.0
        self._next_needs = 0
        self._tokens_left: int | None = None
        self._tokens_back_at = 0.0

    def ask(self, messages: Sequence[Message], tools: Sequence[Tool]) -> Answer:
        body = {
            "model": self.settings.model,
            "messages": list(messages),
            "tools": list(tools),
            "tool_choice": "auto",
            "temperature": self.settings.temperature,
            "seed": self.settings.seed,
            "reasoning_effort": self.settings.reasoning_effort,
            "max_completion_tokens": self.settings.max_tokens,
        }
        problem = ""
        for attempt in range(1, ATTEMPTS + 1):
            self._count_request()
            self._wait_for_tokens()
            self._wait_for_turn()
            try:
                response = self._client.post(
                    self._url, json=body, headers=self._headers
                )
            except httpx2.TimeoutException:
                problem = "did not answer in time"
                pause = RETRY_SECONDS
            except httpx2.HTTPError:
                problem = "could not be reached"
                pause = RETRY_SECONDS
            else:
                self._read_limits(response.headers)
                if response.status_code == 200:
                    return self._read_answer(response)
                problem, pause = _refusal(response)
            if pause is None or attempt == ATTEMPTS:
                break
            self._wait(pause, "to ask the language model again")
        raise LLMUnavailable(f"the language model {problem}")

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _count_request(self) -> None:
        if self.usage.requests >= self.settings.max_requests:
            raise LLMUnavailable(
                f"this run has used its {self.settings.max_requests} requests to the "
                "language model"
            )
        self.usage.requests += 1

    def _wait_for_tokens(self) -> None:
        """Let the provider's minute pass when the next request would not fit in it."""
        if self._tokens_left is None or self._tokens_left >= self._next_needs:
            return
        self._wait(
            self._tokens_back_at - self._clock(),
            "for the language model's limit of tokens a minute",
        )
        self._tokens_left = None

    def _wait_for_turn(self) -> None:
        """Leave ``seconds_apart`` between two requests, without a line for each."""
        if not self._seconds_apart:
            return
        early = self._next_turn - self._clock()
        if early > 0:
            self._sleep(early)
        self._next_turn = self._clock() + self._seconds_apart

    def _wait(self, seconds: float, why: str) -> None:
        seconds = min(seconds, PATIENCE_SECONDS)
        if seconds <= 0:
            return
        if seconds >= 5:
            self._tell(f"Waiting {seconds:.0f} seconds {why}.")
        self._sleep(seconds)

    def _read_limits(self, headers: Mapping[str, str]) -> None:
        """Groq counts requests by the day and tokens by the minute in these headers.
        A provider that sends none is never waited for."""
        requests = _whole(headers.get("x-ratelimit-remaining-requests"))
        if requests is not None:
            self.usage.requests_left_today = requests
        self._tokens_left = _whole(headers.get("x-ratelimit-remaining-tokens"))
        back = _seconds(headers.get("x-ratelimit-reset-tokens"))
        self._tokens_back_at = self._clock() + (back or 0.0)

    def _read_answer(self, response: httpx2.Response) -> Answer:
        try:
            body = response.json()
            message = body["choices"][0]["message"]
            answer = Answer(
                text=str(message.get("content") or ""),
                tool_calls=tuple(
                    ToolCall(
                        id=str(call["id"]),
                        name=str(call["function"]["name"]),
                        arguments=_as_json(call["function"]["arguments"]),
                    )
                    for call in message.get("tool_calls") or ()
                ),
            )
            usage = body.get("usage") or {}
            prompt = int(usage.get("prompt_tokens") or 0)
            completion = int(usage.get("completion_tokens") or 0)
            details = usage.get("prompt_tokens_details") or {}
            cached = int(details.get("cached_tokens") or 0)
        except (ValueError, LookupError, TypeError, AttributeError) as exc:
            raise LLMUnavailable(
                "the language model gave an answer that could not be read"
            ) from exc
        self.usage.prompt_tokens += prompt
        self.usage.cached_tokens += cached
        self.usage.completion_tokens += completion
        # The next request holds this one and its answer, and may use a full answer more.
        self._next_needs = prompt + completion + self.settings.max_tokens
        _note(self.usage.answered_as, body.get("model"))
        _note(self.usage.fingerprints, body.get("system_fingerprint"))
        return answer


class MockModel:
    """Plays back fixed answers, one per question, and keeps the questions."""

    def __init__(self, answers: Sequence[Answer | LLMUnavailable]) -> None:
        self.settings = ModelSettings(base_url="mock", model="mock-1.0")
        self.usage = Usage()
        self.asked: list[list[Message]] = []
        self.offered: list[Tool] = []
        self._answers = list(answers)

    def ask(self, messages: Sequence[Message], tools: Sequence[Tool]) -> Answer:
        self.asked.append([dict(message) for message in messages])
        self.offered = list(tools)
        self.usage.requests += 1
        _note(self.usage.answered_as, self.settings.model)
        if not self._answers:
            raise LLMUnavailable("the mock language model has no more answers")
        answer = self._answers.pop(0)
        if isinstance(answer, LLMUnavailable):
            raise answer
        return answer


def _refusal(response: httpx2.Response) -> tuple[str, float | None]:
    """What went wrong, and how long to wait before asking again; None means that
    asking again will not help."""
    status = response.status_code
    code = _error_code(response)
    problem = f"answered with HTTP {status}" + (f" ({code})" if code else "")
    if status == 429:
        wait = _seconds(response.headers.get("retry-after"))
        if wait is not None and wait > PATIENCE_SECONDS:
            minutes = int(wait // 60) + 1
            return f"{problem}: its limit is used up for about {minutes} minutes", None
        return problem, RATE_LIMIT_SECONDS if wait is None else wait
    if status >= 500:
        return problem, RETRY_SECONDS
    if code == "tool_use_failed":
        # The model wrote a tool call the provider could not read. It often does not
        # the next time.
        return problem, 0.0
    return problem, None


def _error_code(response: httpx2.Response) -> str:
    """The provider's short error code, and nothing else it wrote."""
    try:
        code = response.json()["error"]["code"]
    except (ValueError, LookupError, TypeError):
        return ""
    known = isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{1,40}", code)
    return code if known else ""


def _as_json(arguments: object) -> str:
    """The arguments as JSON text, which is how most providers already send them."""
    return arguments if isinstance(arguments, str) else json.dumps(arguments)


def _whole(text: str | None) -> int | None:
    return int(text) if text is not None and re.fullmatch(r"\d{1,12}", text) else None


def _seconds(text: str | None) -> float | None:
    """A wait as the headers give it: 7.66s, 2m59.56s, 120ms, or a number of seconds."""
    if text is None:
        return None
    if re.fullmatch(r"\d{1,9}(\.\d+)?", text):
        return float(text)
    parts = _DURATION.findall(text)
    if not parts or "".join(number + unit for number, unit in parts) != text:
        return None
    return sum(float(number) * _UNITS[unit] for number, unit in parts)


def _note(names: list[str], name: object) -> None:
    if isinstance(name, str) and name and name not in names:
        names.append(name)
