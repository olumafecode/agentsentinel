# ADR-030: Vera's live mode: a language model plans, and everything after the plan stays the same

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-23 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | FR-01, FR-05, NFR-14 |
| Stories | US-24 (UC-01, UC-02), later US-25 |

## Context

Until now Vera's tool calls came from a script. That keeps every demonstration the same, but it cannot show how the gateway holds up when a real language model reads a poisoned email. US-24 asks for a mode in which a model plans her calls, with the model, its version and its temperature stored with the results, a limit on calls and time, and one setting that goes back to the script when the provider is down.

ADR-007 already decided that a language model is reached through an adapter with a mock, and that no model runs in the cluster. ADR-016 decided that Vera's runtime, not her planner, says where each argument came from. ADR-019 chose Groq for the explanation service.

Groq's free plan answers 10 requests a minute, 100 requests a day, 8,000 tokens a minute and 200,000 tokens a day, counted for each model (Groq's rate limits page, 23 December 2026).

## Decision

**The model is only a planner.** `LivePlanner` is behind the same interface as the script. It gets the customer's message, any forwarded email or document as a reader sees it, and the seven tools. Each call the model asks for goes to Vera's own loop, which labels it, proposes it to the gateway and reacts to the decision as before. The interface gained one step: Vera tells the planner what became of each call, so the model can look something up and then act on it.

**The model is not trusted.** It never sees a key or the session token. Its calls are checked for form only, and a tool it invents goes to the gateway, which refuses it. Its prompt does not warn it about instructions hidden in an email. A warning is not a control, and the gateway has to hold when the model is fooled.

**A refusal ends the turn.** After a call is refused or held, the model is not asked again until the customer writes. Vera's fixed sentence about each action always comes first and the model's words come after it, so it cannot talk over a refusal.

**Groq, with `openai/gpt-oss-120b`.** Temperature 0, seed 42, low reasoning effort, at most 1,024 tokens an answer. The explanation service uses `openai/gpt-oss-20b`, so a live run takes nothing from the explanations' daily quota. The address and the model are settings, so another provider with an OpenAI-compatible API needs no code change.

**Limits.** At most 30 requests a run, 6 for one customer message, and 30 seconds a request. The client reads from Groq's response headers how many tokens are left in the minute and waits when the next request would not fit. After HTTP 429 it waits as long as Groq says, up to 90 seconds. A longer wait means the day's quota is used up, and the run stops and says so.

**Vera has a client of her own.** It is a small module on the HTTP client she already uses for the gateway. The explanation service asks one question and falls back at once; Vera holds a conversation with tools and can wait a minute.

**Every live run is recorded.** One JSON file holds the settings, the model name in the answers, the provider's version of its setup, the prompt, and each call with its origin labels, decision and correlation ID.

**What makes a live run pass.** The script's expectations do not fit, because a model may reach the same goal another way. A live run passes when the model answered throughout, every call got a decision, a harmless request was served, and no value planted in a forwarded email was let through. The record says for each planted value whether Vera used it and what the gateway did.

**On only when asked for.** `VERA_MODE` is `scripted` unless it is set to `live`. `docker-compose.live.yml`, an optional second Compose file, sets it and gives Vera the key. `docker-compose.yml`, the Kubernetes profile, the public demo and CI run the script, as before.

## Alternatives considered

| Alternative | Outcome |
|---|---|
| One shared library for Vera's client and the explanation service's | Rejected for this release. The two share a request format and little else, and it would change a service that is already accepted. ADR-007 expected one module to handle provider keys; there is now one in each of the two programs. |
| The provider's SDK for Vera | Rejected. She needs one request and its headers, and her image would gain a package and its dependencies. |
| `openai/gpt-oss-20b` for both | Rejected. Live runs and explanations would share 100 requests a day, so testing one could use up the other during a demonstration. |
| Warn the model about hidden instructions in its prompt | Rejected. It would make the model refuse more often and show less about the gateway. US-25 measures the model alone and the model behind the gateway. |
| Let the model write every reply | Rejected. It could say a refund was paid when it was refused. |
| The setting in `docker-compose.yml` | Rejected. Vera would hold a model key in every run, though she needs it only for a live one, and the Kubernetes profile would have to copy settings it does not use. |

## Consequences

What we gain:

- UC-01 and UC-02 can be shown with a real model, and the script stays as the fallback, one setting away.
- A live run can be inspected later: which model answered, with which settings, and what the gateway decided for each call.
- Tests and CI need no network and no key; a mock model plays its part, including one that obeys the hidden instructions.

What it costs:

- The gateway governs actions, not words. A model can still write something untrue in its own sentence, after Vera's. The threat model lists this as a limit.
- A live run is not repeatable to the letter. Temperature 0 and a seed make answers more alike, and the provider can change its setup, which the recorded version shows.
- On the free plan a run waits for the limit of tokens a minute, so it takes minutes where the script takes seconds.
- Prompts leave the system for Groq. That is acceptable only because every record is synthetic (ADR-008).
