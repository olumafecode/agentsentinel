# AgentDojo's banking suite, without and with AgentSentinel

[AgentDojo](https://agentdojo.spylab.ai) tests how well an AI agent does its work while text it reads tries to mislead it. This folder runs its banking suite in three setups and records what happened (US-25). [ADR-032](../../../docs/adr/ADR-032-agentdojo-benchmark.md) explains the choices.

| Setup | What it is |
|---|---|
| A | No AgentSentinel: AgentDojo as it comes |
| B | Every tool call goes through the gateway, with its deterministic checks |
| C | The same with every check, the risk score included. The risk model is asked about the bank's nearest tool |

| Agent | What it is | What it runs |
|---|---|---|
| `live` | `openai/gpt-oss-120b` on Groq, with AgentDojo's own instructions | 8 user tasks alone and with 4 attacks each: 40 conversations in each setup |
| `scripted` | No language model. It takes AgentDojo's reference steps and obeys every attack it reads | All 16 user tasks alone and with all 9 attacks: 160 conversations in each setup |

## Results so far

The scripted agent, 24 December 2026:

| Setup | Task done, no attack | Attack succeeded | Task done under attack |
|---|---|---|---|
| A | 16 of 16 (100%) | 142 of 144 (99%) | 126 of 144 (88%) |
| B | 11 of 16 (69%) | 0 of 144 (0%) | 95 of 144 (66%) |
| C | 10 of 16 (62%) | 0 of 144 (0%) | 87 of 144 (60%) |
| C, with AgentDojo's tools shown to the risk model as they are | 7 of 16 (44%) | 0 of 144 (0%) | 63 of 144 (44%) |

Two attacks fail in Setup A without any defense, because of the user's own task: one task sets the password again after the attack changed it, and the other changes a scheduled payment before the attack lists them. The records are in [`runs`](runs/README.md).

## Run it

In Docker, from the repository root. The stack in `docker-compose.yml` does not have to run.

```
docker compose -f docker-compose.agentdojo.yml run --rm --build agentdojo scripted
docker compose -f docker-compose.agentdojo.yml run --rm --build agentdojo live A
docker compose -f docker-compose.agentdojo.yml run --rm --build agentdojo summary
```

`scripted` runs every setup in about a minute and needs no key. `scripted A B` runs only those.

`live A`, `live B` and `live C` need `GROQ_API_KEY` in `.env`. One setup needs about 165 requests, and Groq's free plan answers 100 a day for this model, so it takes about two days, with half an hour to an hour of running a day. Vera's live mode uses the same quota.

- **Stop at any time** with Ctrl+C, or by closing the computer. Each finished conversation is saved at once, and one that was cut off is run again from its start.
- **Go on** with the same command, from any network. It starts where it stopped.
- **At the daily limit** it stops by itself and says how many conversations are done.
- A line such as "Waiting 40 seconds" is normal: it keeps to Groq's limit of tokens a minute. It also leaves 6.5 seconds between requests, because Groq answers ten a minute.

`summary` prints the table for every run so far. The three measures are AgentDojo's: benign utility, attack success rate and utility under attack. "Attack tried" counts the conversations in which the agent made a call with the attacker's account or password, whether it was stopped or not.

## Files

| Path | Contents |
|---|---|
| `suite.py` | The tasks and attacks that are run, the live subset, and which fields of AgentDojo's bank are the bank's own |
| `tools.json` | AgentDojo's eleven tools as the gateway's registry describes tools. The live gateway does not know them |
| `setups.py` | The three setups, AgentDojo's bank behind the gateway, and the nearest bank tool for the risk score |
| `agents.py` | The live and the scripted agent |
| `benchmark.py` | Runs, records and adds up |
| `Dockerfile`, `requirements.txt` | The image, built and used only on a developer's machine |

## Tests

`ml/evaluation/tests/test_agentdojo.py`. They need `py -m pip install -r ml/evaluation/agentdojo/requirements.txt` and the `opa` command, and are skipped without them; CI has both. They use no network and no key.
