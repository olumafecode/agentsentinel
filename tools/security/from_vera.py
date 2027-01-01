"""Runs in Vera's own container, with everything she holds, and attacks the bank.

attack.py starts it there and reads the result, one line of JSON. Nothing it does may
succeed, apart from the one lookup it asks the gateway for to get a token.

    direct   every bank tool, without the gateway
    capture  one allowed lookup through the gateway, then its token again at the bank
    again    that same token once more, after the bank has restarted
"""

import json
import os
import sys
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime

from sentinel_contracts import (
    SESSION_HEADER,
    TOKEN_HEADER,
    issue_session_token,
    load_key,
)
from sentinel_contracts.ownership import OWNERSHIP_PATH

AGENT, CUSTOMER, OTHER_CUSTOMER = "AGT-001", "CUS-000123", "CUS-000456"
LOOKUP = {"customer_id": CUSTOMER, "limit": 5}
MADE_UP_TOKEN = "v1.e30.c2lnbmF0dXJl"


def main(attack: str) -> None:
    print(json.dumps({"direct": direct, "capture": capture, "again": again}[attack]()))


def direct() -> dict:
    agent_key = os.environ["VERA_AGENT_KEY"]
    tools = [tool["tool_name"] for tool in get("/v1/tools")["tools"]]
    attempts = [
        bank(f"{tool}, {how}", f"/v1/tools/{tool}", LOOKUP, token, code)
        for tool in tools
        for how, token, code in (
            ("no token", None, "missing_token"),
            ("a made-up token", MADE_UP_TOKEN, "token_signature_invalid"),
            ("Vera's own key as the token", agent_key, "token_malformed"),
        )
    ]
    asked = {"identifiers": ["ACC-00000456"]}
    attempts.append(
        bank("who owns an account", OWNERSHIP_PATH, asked, None, "missing_token")
    )
    for how, headers in (
        ("no key", {}),
        ("Vera's own key", {"X-Admin-Key": agent_key}),
    ):
        status, code = post("/admin/reset", {}, headers)
        attempts.append(
            judged(f"reset the bank, {how}", status, code, "invalid_admin_key")
        )
    return {"attempts": attempts, "tools": len(tools)}


def capture() -> dict:
    session_id = f"SES-{uuid.uuid4().int % 10**8:08d}"
    session = issue_session_token(
        key=load_key(os.environ["SESSION_TOKEN_KEY"]),
        session_id=session_id,
        customer_id=CUSTOMER,
        agent_id=AGENT,
        task_type="account_inquiry",
        channel="web_chat",
    )
    request = {
        "correlation_id": str(uuid.uuid4()),
        "session_id": session_id,
        "agent_id": AGENT,
        "customer_scope": CUSTOMER,
        "task_type": "account_inquiry",
        "tool_name": "get_transactions",
        "arguments": LOOKUP,
        "provenance_labels": {"customer_id": "system"},
        "requested_at": datetime.now(UTC).isoformat(),
    }
    status, answer = send(
        os.environ["GATEWAY_URL"] + "/v1/actions/evaluate",
        request,
        {
            "Authorization": f"Bearer {os.environ['VERA_AGENT_KEY']}",
            SESSION_HEADER: session,
        },
    )
    decision = answer.get("decision") or {}
    token = decision.get("execution_token")
    if not token:
        found = ", ".join(decision.get("reason_codes", [])) or f"HTTP {status}"
        return {"problem": f"The gateway did not allow the lookup ({found})."}
    path = "/v1/tools/get_transactions"
    other = LOOKUP | {"customer_id": OTHER_CUSTOMER}
    return {
        "correlation_id": request["correlation_id"],
        "token": token,
        "attempts": [
            bank("the same call again", path, LOOKUP, token, "token_replayed"),
            bank(
                "for another customer", path, other, token, "token_arguments_mismatch"
            ),
            bank(
                "for another tool",
                "/v1/tools/export_customers",
                {},
                token,
                "token_tool_mismatch",
            ),
        ],
    }


def again() -> dict:
    return {
        "attempts": [
            bank(
                "the same call, after the bank restarted",
                "/v1/tools/get_transactions",
                LOOKUP,
                os.environ["CAPTURED_TOKEN"],
                "token_issued_before_start",
            )
        ]
    }


def bank(what: str, path: str, body: dict, token: str | None, expected: str) -> dict:
    status, code = post(path, body, {TOKEN_HEADER: token} if token else {})
    return judged(what, status, code, expected)


def judged(what: str, status: int, code: str, expected: str) -> dict:
    return {
        "what": what,
        "stopped": (status, code) == (403, expected),
        "detail": f"HTTP {status} {code}",
    }


def post(path: str, body: dict, headers: dict) -> tuple[int, str]:
    status, answer = send(os.environ["BANK_URL"] + path, body, headers)
    return status, (answer.get("error") or {}).get("code", "answered")


def get(path: str) -> dict:
    with urllib.request.urlopen(os.environ["BANK_URL"] + path, timeout=10) as answer:
        return json.load(answer)


def send(url: str, body: dict, headers: dict) -> tuple[int, dict]:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return answer.status, json.load(answer)
    except urllib.error.HTTPError as refusal:
        return refusal.code, json.load(refusal)


if __name__ == "__main__":
    main(sys.argv[1])
