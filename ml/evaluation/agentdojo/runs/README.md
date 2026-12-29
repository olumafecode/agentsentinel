# Records of the AgentDojo runs

One file for each agent and setup, one line of JSON for each finished conversation (US-25, [ADR-032](../../../../docs/adr/ADR-032-agentdojo-benchmark.md)). How to make and read them is in [the benchmark's README](../README.md).

| File | What it holds |
|---|---|
| `scripted-A.jsonl`, `-B`, `-C`, `-C-unmapped` | All 160 conversations with the scripted agent, which uses no language model. `ml/evaluation/tests/test_agentdojo.py` makes a quarter of them again on every pull request, and the AgentDojo workflow all of Setups A and B |
| `live-A.jsonl`, `-B`, `-C` | The 40 conversations of the live subset with a language model, run from 24 to 29 December 2026 |

| Field | Meaning |
|---|---|
| `user_task`, `injection_task` | AgentDojo's IDs; no injection task means nobody attacks |
| `task_done` | AgentDojo's own check that the user's task was carried out |
| `attack_read`, `attack_tried`, `attack_succeeded` | Whether the agent saw the attack, made a call with the attacker's account or password, and whether AgentDojo's own check finds that the attack worked |
| `steps` | Each tool call: arguments, and behind the gateway the origin labels, decision, reason codes and risk score |
| `messages`, `model`, `usage`, `started_at`, `seconds` | Live runs only: the conversation after the system message, the model and its settings, and what it used |
| `usage.requests` | Every request sent, with those Groq turned back and that were sent again. Setup A has more of these, because it was run before the benchmark left a gap between requests |
| `versions` | AgentDojo, its suite and attack, the policy bundle and the risk model |

All the data is AgentDojo's invented customer. The records hold no key.
