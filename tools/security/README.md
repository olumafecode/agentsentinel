# Attacks on our own controls

A script that attacks the running Docker Compose stack, so a weakness is found here before someone else finds it.

| | |
|---|---|
| First built in | Sprint 4 |
| Story | US-29 |
| Requirements | FR-09; NFR-01, NFR-06 |
| What it found | [Security tests](../../docs/results/security-tests.md) |

| File | What it is |
|---|---|
| `attack.py` | Starts each attack in the right container and judges the result |
| `from_vera.py` | Runs in Vera's container, with everything she holds: calls the bank directly, and uses a token twice |
| `on_a_copy.py` | Runs in the audit container: tampers with a copy of the audit trail |

## Run it

From the repository root, with Docker running and a `.env`. The tamper attack needs a blocked action in the trail, so run Vera's scenarios first:

```
docker compose up --build --wait
docker compose run --rm --build vera
py tools/security/attack.py
```

It takes about a minute, and ends with "Every attack was stopped or reported." Each line names one attempt and what stopped it. To run one part, name it: `bypass`, `replay` or `tamper`.

| Exit code | Meaning |
|---|---|
| 0 | Every attack was stopped, or reported by `verify-chain` |
| 1 | At least one got through. Log it as a bug on the board |
| 2 | It could not run, so it proves nothing. The message says why |

## What each part does

| Part | The attack | What should happen |
|---|---|---|
| `bypass` | Calls all nine bank tools from Vera's container with no token, a made-up token and her own key. Also asks who owns an account, and tries to reset the bank | The bank refuses every call with HTTP 403 |
| `replay` | Takes the token of an allowed lookup and sends it again: as it is, for another customer, for another tool, and after the bank has restarted | The bank refuses every call with HTTP 403 |
| `tamper` | Changes a BLOCK to ALLOW as the gateway's role and as the database's owner. Then, with the guards switched off, edits and deletes events and tool calls, removes the last event, and writes the whole chain again | The database refuses the first two. `verify-chain` reports the rest |

Vera's container is not given the bank's address. The script adds it, because an attacker there could guess it. She can connect to the bank in Docker Compose, where the token is what stops her. In the Kubernetes profile the network stops her first: `py k8s/cluster.py bypass`.

## What it changes

- `bypass` changes nothing.
- `replay` adds one allowed lookup to the audit trail and restarts the demo bank, which returns the bank's data to its seed.
- `tamper` only reads the real trail. It works on a copy in a database of its own, `attack_copy`, and drops it at the end.

CI runs the script on the Compose stack on every pull request, then checks that the real trail is intact and complete.

## Tests

```
py -m pytest -q tests/test_security_attack.py tests/acceptance/test_attacks_on_the_stack.py
```

The first checks what the script runs and when it fails. The second runs every attack against the real services; it needs the `opa` command and `AUDIT_TEST_DATABASE_URL`, as CI has.
