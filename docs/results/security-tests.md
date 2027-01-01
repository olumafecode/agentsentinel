# Security tests: what we tried on our own controls

| | |
|---|---|
| Story | US-29 (FR-09, NFR-01) |
| Done | 1 January 2027 |
| Script | [`tools/security`](../../tools/security/README.md), run by CI on every pull request |
| Threats | T-04, T-06, T-07, T-22 and T-24 in the [threat model](../architecture/threat-model.md) |

We attacked AgentSentinel as a compromised agent, with everything Vera holds, and as a dishonest owner of the audit database. We also sent the gateway values an ordinary client never would.

## What we found

- **No direct call to the bank worked.** It refused all 30 calls made from Vera's container.
- **Five weaknesses were real, and all five are fixed.** Two let something wrong happen: a used token could work again, and one odd number could make an honest audit trail look tampered with. Two were changes to the trail that `verify-chain` did not report. One crashed a request without a trace of it in the trail.
- **None of them let an action through that the gateway had refused.**

## Results

| Attack | Before | Now |
|---|---|---|
| Call each of the nine bank tools without the gateway: no token, a made-up token, Vera's own key | Refused | Refused |
| Ask the bank who owns an account; reset the bank | Refused | Refused |
| Connect to the bank from the agent's pod in Kubernetes | Refused by the network (US-23a) | Refused by the network |
| Use a token again, or for another customer or tool | Refused | Refused |
| **Use a token again after the bank has restarted** | **Accepted** | Refused |
| Change an audit event as the gateway's role, or as the owner | Refused by the database | Refused by the database |
| Switch the guard off, then change or delete an event | Reported | Reported |
| **Switch the guard off, then change or delete a row of `tool_calls`** | **Not reported** | Reported |
| **Remove the last events, or change one and write every later hash again** | **Not reported** | Reported, if a hash from an earlier check was kept |
| **Send a number such as `1e16` or `-0.0` in a request** | **The chain read as broken from then on** | The chain stays intact |
| **Send `1e400`, or half of a surrogate pair** | **HTTP 500, and nothing in the trail** | Refused with HTTP 400 |

## The five weaknesses

| Weakness | How far it reached | Fix |
|---|---|---|
| The demo bank keeps the used tokens in memory, so a restart forgot them | A captured token worked once more if the bank restarted within the token's 60 seconds. It still allowed only the exact call it was issued for | The bank refuses every token issued before it started |
| `audit.tool_calls` is not in the hash chain | The owner of the database could change what an earlier action asked for. The risk check reads a customer's history from this table, so its scores could be changed without a trace | `verify-chain` compares each row with the request in its event, which is in the chain |
| The chain cannot show what is missing at its end | The owner of the database could remove the newest events, or change one and work out every later hash again. ADR-014 named the first | `verify-chain --kept-hash` checks that the chain still holds the latest hash of an earlier check |
| PostgreSQL gives some numbers back in another form than they were sent in | An agent with a valid key could make the chain read as broken with one request. The trail is append-only, so it would have stayed that way, and hidden a real change | The hash covers the number as PostgreSQL returns it |
| Python reads some values that cannot be written again | The request ended in an error that the trail did not show. Nothing ran | The gateway refuses such a body as `invalid_json` |

## What is left

| Limit | Why it stays |
|---|---|
| If the gateway cannot reach the bank for an allowed action, Vera's answer still holds an unused token. For up to 60 seconds she could make that one call herself, unchanged, while the trail says it failed | ADR-012 accepted this, because the contract puts the token in every ALLOW. It needs the connection to fail and come back while the bank stays up: after a restart the bank refuses the token. In Kubernetes the network stops the call |
| `--kept-hash` helps only if somebody keeps the hash | It is a habit, not a control. A real deployment would send each hash to a system the database's owner cannot change |
| A token issued in the very second the bank starts could be used twice | Tokens carry whole seconds. A container takes longer than that to restart |
| We attacked our own work | Nobody outside the team has tested it |

## Run it again

```
docker compose up --build --wait
docker compose run --rm --build vera
py tools/security/attack.py
```

The odd values are in `tests/acceptance/test_odd_values_in_the_trail.py`, which CI runs on every pull request. The Kubernetes test is `py k8s/cluster.py bypass`.
