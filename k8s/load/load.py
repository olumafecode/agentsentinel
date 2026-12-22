"""Load on the gateway, to make its autoscaler act (US-23b.2). The Job in this folder
runs it in the agent's image: py k8s/cluster.py scale

It signs a customer in and sends the gateway one lookup, which the gateway decides.
Then WORKERS threads send copies of that same request for SECONDS seconds. The gateway
checks the agent's key on every copy and answers it from the record of decisions its
replicas share (ADR-028). So the load costs CPU at every replica, but only the first
request is decided, run and audited: it adds one action to the audit trail, spends none
of the agent's velocity limits and cannot get her quarantined.

Each thread opens a new connection every REQUESTS_PER_CONNECTION requests. Kubernetes
chooses a replica per connection, so replicas added during the load get their share.

At the end it prints what came back as one line of JSON. It fails if any copy was
decided again, or if none was answered.
"""

import http.client
import json
import os
import sys
import threading
import time
import uuid
from collections import Counter
from datetime import UTC, datetime
from urllib.parse import urlsplit

from banking_agent.config import VeraSettings
from banking_agent.gateway import EVALUATE_PATH, GatewayClient
from banking_agent.identity import IdentityStandIn
from sentinel_contracts import (
    SESSION_HEADER,
    ProtectedActionRequest,
    TaskType,
    load_key,
)

SECONDS = 180
WORKERS = 8
REQUESTS_PER_CONNECTION = 50
TIMEOUT_SECONDS = 15
PAUSE_SECONDS = 0.2
"""How long a thread waits after a request that got no answer from the record."""
CUSTOMER = "CUS-000123"
REPLAY_HEADER = "X-Idempotent-Replay"

ANSWERED = "answered from the record"
AGAIN = "decided again"
NO_ANSWER = "no answer"


def lookup(settings: VeraSettings, session) -> ProtectedActionRequest:
    """The customer's own recent transactions, as Vera asks for them in UC-01."""
    return ProtectedActionRequest(
        correlation_id=str(uuid.uuid4()),
        session_id=session.session_id,
        agent_id=settings.agent_id,
        customer_scope=session.customer_id,
        task_type=session.task_type,
        tool_name="get_transactions",
        arguments={"customer_id": session.customer_id, "limit": 5},
        provenance_labels={"customer_id": "system"},
        requested_at=datetime.now(UTC),
    )


def send_copies(url: str, body: bytes, headers: dict, until: float) -> Counter:
    """Send copies of one request until the time is up, and count what came back."""
    address = urlsplit(url)
    seen: Counter = Counter()
    connection = None
    left = 0
    while time.monotonic() < until:
        if connection is None:
            connection = http.client.HTTPConnection(
                address.hostname, address.port, timeout=TIMEOUT_SECONDS
            )
            left = REQUESTS_PER_CONNECTION
        try:
            connection.request("POST", EVALUATE_PATH, body, headers)
            answer = connection.getresponse()
            answer.read()
        except (OSError, http.client.HTTPException):
            seen[NO_ANSWER] += 1
            connection.close()
            connection = None
            time.sleep(PAUSE_SECONDS)
            continue
        if answer.status != 200:
            seen[f"HTTP {answer.status}"] += 1
            time.sleep(PAUSE_SECONDS)
        elif answer.getheader(REPLAY_HEADER) == "true":
            seen[ANSWERED] += 1
        else:
            seen[AGAIN] += 1
        left -= 1
        if left == 0:
            connection.close()
            connection = None
    if connection is not None:
        connection.close()
    return seen


def run(
    settings: VeraSettings,
    session_key: bytes,
    *,
    seconds: float = SECONDS,
    workers: int = WORKERS,
) -> dict:
    session = IdentityStandIn(session_key).sign_in(
        CUSTOMER, TaskType.ACCOUNT_INQUIRY, agent_id=settings.agent_id
    )
    request = lookup(settings, session)
    vera = GatewayClient(settings.gateway_url, settings.agent_key)
    try:
        first = vera.evaluate(request, session.token)
    finally:
        vera.close()

    body = json.dumps(request.model_dump(mode="json")).encode()
    headers = {
        "Authorization": f"Bearer {settings.agent_key}",
        "Content-Type": "application/json",
        SESSION_HEADER: session.token,
    }
    seen: Counter = Counter()
    lock = threading.Lock()
    until = time.monotonic() + seconds

    def work() -> None:
        found = send_copies(settings.gateway_url, body, headers, until)
        with lock:
            seen.update(found)

    threads = [threading.Thread(target=work) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return {
        "correlation_id": request.correlation_id,
        "decision": first.decision.decision.value,
        "seconds": seconds,
        "answers": dict(seen),
    }


def main() -> int:
    result = run(
        VeraSettings.from_env(), load_key(os.environ.get("SESSION_TOKEN_KEY", ""))
    )
    print(json.dumps(result), flush=True)
    answers = result["answers"]
    return 0 if answers.get(ANSWERED) and not answers.get(AGAIN) else 1


if __name__ == "__main__":
    sys.exit(main())
