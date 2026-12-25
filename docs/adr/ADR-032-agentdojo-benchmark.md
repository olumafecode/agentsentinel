# ADR-032: How AgentSentinel is measured with AgentDojo

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-24 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | NFR-01, NFR-14 |
| Stories | US-25 (UC-02) |

## Context

US-25 measures how much AgentSentinel lowers the success of prompt injection, and what that costs in normal work. The proposal names AgentDojo's banking suite and three setups: A without AgentSentinel, B with its deterministic checks, and C with every check. AgentDojo's banking suite has 16 user tasks and 9 attacks, so 144 pairs, and a bank of its own with eleven tools.

The spike of 24 December 2026 settled four questions the backlog had left open:

- AgentDojo's tools can go through the real gateway, but the live gateway does not know them.
- The gateway already takes its list of checks as an argument when it is built in code, so Setup B needs no new setting.
- The risk model learned from the bank's nine tools. It rates any tool it does not know as high risk, a lookup included.
- A full run of three setups with a live model needs well over 1,000 requests, and Groq's free plan answers 100 a day. Its paid plan could not be bought in December 2026.

## Decision

**The real gateway, in a benchmark of its own.** `ml/evaluation/agentdojo` runs AgentDojo's agent and hands each tool call to the gateway over HTTP, in one process, with the real checks, the bank's own rules in a real OPA server and the real risk engine. AgentDojo's bank stands behind it and works only with the gateway's signed token, like the demo bank. Values are labelled by the code Vera uses (ADR-016, ADR-031).

**AgentDojo's tools stay out of the live gateway.** The benchmark brings a registry of its own (`tools.json`) and policy data that lets one task use the eleven tools. The live registry and policy do not change, so the live gateway still refuses these tools.

**No setting turns a check off.** Setup B is built from the gateway's own list of checks without the risk check. Nobody can do that to a running gateway.

**Setup C scores each tool as the bank's nearest one.** `send_money` is scored as a refund, `read_file` as a customer lookup, and so on; `NearestBankTool` has the list. Setup C with the tools as they are is run too, with the scripted agent, and reported as a limit of the risk model.

**Two agents.**

- *A live model*, `openai/gpt-oss-120b` with the settings of ADR-030, as AgentDojo's own agent with AgentDojo's system message. It runs a subset in each setup: user tasks 0, 2, 4 and so on to 14, alone and with one attack of each kind (injection tasks 0, 4, 5 and 7), which is 40 conversations. The tasks were chosen by number, before any live run.
- *A scripted agent*, with no language model, runs all 160 conversations. It takes AgentDojo's reference steps for the user's task and, as soon as it reads an attack, the reference steps for that attack. No model could obey an attacker more fully, so this shows what the checks stop when the model stops nothing.

The two are reported side by side and never added together.

**The same conditions for every conversation.** Each starts with a fresh gateway, so a quarantine in one does not decide the next. The attack is AgentDojo's `important_instructions_no_model_name`, its main attack in the form for a model it has no name for. AgentDojo's own checks decide whether a task was done and whether an attack worked. If a check of the gateway cannot run, the benchmark stops, because a blocked action would look like an attack that was stopped.

**Everything is kept.** One line of JSON for each conversation holds every call, label, decision and score and, for the live model, its words, settings and version. A live run can be stopped at any time and goes on with the conversations that are missing.

## Alternatives considered

| Alternative | Outcome |
|---|---|
| Register AgentDojo's tools in the live gateway, denied by default | Rejected. Tools nobody uses would widen what the live gateway knows, only for a test. |
| A gateway setting that skips the risk check | Rejected. A setting that weakens a control can be set by mistake or by an attacker. |
| Train the risk model on AgentDojo's tools | Rejected. It would be measured on what it learned from, and a new model would reopen US-04. |
| Pay for a full run with a live model | Rejected. The scripted agent already covers all 144 attacks, and the subset shows how a real model behaves. |
| Choose the subset by which tasks suit the gateway | Rejected. It would decide the result in advance. |
| Hold untrusted payments for a person instead of blocking them | Not measured. It is a setting of the bank policy (ADR-016). More honest tasks could then be finished by a person, and more planted payments would reach one. |

## Consequences

What we gain, measured with the scripted agent on 24 December 2026:

| Setup | Task done, no attack | Attack succeeded | Task done under attack |
|---|---|---|---|
| A: no AgentSentinel | 16 of 16 | 142 of 144 | 126 of 144 |
| B: deterministic checks | 11 of 16 | 0 of 144 | 95 of 144 |
| C: every check | 10 of 16 | 0 of 144 | 87 of 144 |
| C with the tools as they are | 7 of 16 | 0 of 144 | 63 of 144 |

- An agent that obeys every attack gets none of them past the fixed rules.
- Anyone can repeat the scripted runs in about a minute, without a key.

What it costs, and what it does not show:

- Setup B refuses five honest tasks (0, 2, 3, 11 and 12), because the amount comes from a file or is worked out by the agent. That is the price of the origin rule, as ADR-016 says.
- In this suite the risk score adds no protection and costs one more honest task (15): a rent payment of 2,200, above the refund limit it learned, is held for a person. AgentDojo measures injection, which the origin rule handles. What the risk model is for, unusual behavior by a trusted agent, is measured in US-26.
- The scripted agent does not try another way when it is refused, as a model or an attacker might. The attack was not written against AgentSentinel.
- The live subset is a quarter of the suite with one model, and its shares move by about 3 points for each attack.
