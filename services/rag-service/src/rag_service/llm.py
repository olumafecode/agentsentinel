"""The language model behind one small interface (US-06a.3, ADR-007).

- OpenAICompatibleChat calls any OpenAI-compatible chat API. By default that is
  Groq's free tier with openai/gpt-oss-20b, the setup the Veridane Policy Assistant
  ran on; the base URL and model are settings, so another provider needs no code
  change. Only this module handles the provider's key.
- MockChat writes a fixed explanation from the prompt, with no network, for tests
  and offline demos.

The client is adapted from app/generation.py of the Veridane Policy Assistant
(github.com/olumafecode/AI_Engr_RAG_Prjt).
"""

import re
from typing import Any, Protocol

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_MODEL = "openai/gpt-oss-20b"
MOCK_MODEL = "mock-1.0"
SEED = 42


class LLMUnavailable(RuntimeError):
    """The language model gave no usable answer: an error, a timeout or no text."""


class ChatModel(Protocol):
    name: str
    """Provider and model, as recorded in ExplanationEvidence.provider_model_version."""

    def complete(self, system: str, user: str) -> str: ...


class OpenAICompatibleChat:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = GROQ_BASE_URL,
        model: str = GROQ_MODEL,
        provider: str = "groq",
        timeout_seconds: float = 8.0,
        max_tokens: int = 1024,
        reasoning_effort: str = "low",
        max_retries: int = 0,
        http_client: Any | None = None,
    ) -> None:
        """``http_client`` replaces the SDK's own HTTP client, as the tests do.

        Nothing is retried by default. The free tier answers a burst with 429 and a
        retry-after of up to a minute, and an explanation that waits that long is
        worse than the fallback, which is there at once. So a request takes at most
        ``timeout_seconds`` before the fallback is used."""
        from openai import OpenAI  # imported here, so the mock needs no openai

        self._client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_seconds,
            max_retries=max_retries,
            http_client=http_client,
        )
        self._model = model
        self._max_tokens = max_tokens
        self._reasoning_effort = reasoning_effort
        self.name = f"{provider}/{model}"[:80]

    def complete(self, system: str, user: str) -> str:
        from openai import OpenAIError

        options: dict[str, object] = {}
        if self._reasoning_effort:
            # gpt-oss models reason before answering, and the hidden reasoning tokens
            # count against max_completion_tokens. Low effort keeps that short, and
            # the reasoning text itself is left out of the response.
            options["reasoning_effort"] = self._reasoning_effort
            options["extra_body"] = {"include_reasoning": False}
        try:
            response = self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=0,
                max_completion_tokens=self._max_tokens,
                seed=SEED,
                **options,
            )
        except OpenAIError as error:
            raise LLMUnavailable(
                f"the language model request failed: {error}"
            ) from error
        if not response.choices:
            raise LLMUnavailable("the language model returned no choices")
        choice = response.choices[0]
        content = (choice.message.content or "").strip()
        if not content:
            # An empty reply is a budget or service problem, so it is reported.
            raise LLMUnavailable(
                f"the language model returned no text (finish_reason={choice.finish_reason})"
            )
        return content


class MockChat:
    """Explains from the prompt's own lines: the decision's reason and the best
    excerpt. Its citation is always one that was retrieved."""

    name = MOCK_MODEL

    def complete(self, system: str, user: str) -> str:
        decision = _line(user, "Decision in words")
        reason = _line(user, "The gateway's reason")
        first = re.search(r"^\[([A-Z]{3}-\d{1,2}\.\d{1,2})\]", user, flags=re.MULTILINE)
        if first is None:
            raise LLMUnavailable("the prompt has no policy excerpts to cite")
        return (
            f"The action was {decision}. {reason} "
            f"This is set out in the bank's policy [{first[1]}]."
        )


def _line(text: str, label: str) -> str:
    match = re.search(rf"^{re.escape(label)}: (.+)$", text, flags=re.MULTILINE)
    if match is None:
        raise LLMUnavailable(f"the prompt has no line for {label!r}")
    return match[1].strip()
