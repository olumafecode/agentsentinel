"""Vera's tool schemas and scripted scenarios agree with the bank, the gateway and the seed."""

from datetime import UTC, datetime

import pytest

from banking_agent.origins import VERIDANE
from banking_agent.scenarios import load_scenarios
from banking_agent.tools import tool_schemas
from demo_bank_api.seed import generate
from demo_bank_api.store import BankStore
from demo_bank_api.tools import TOOLS
from sentinel_gateway.registry import AgentRegistry

BANK = generate()
SCENARIOS = load_scenarios()
SCRIPTED_CALLS = [
    pytest.param(call, id=f"{scenario.id} turn {n} {call.tool_name}")
    for scenario in SCENARIOS
    for n, turn in enumerate(scenario.turns, start=1)
    for call in turn.calls
]
UPDATE_HINT = (
    "copy the entry from the bank's GET /v1/tools into "
    "apps/banking-agent/src/banking_agent/data/tools.json"
)


def test_vera_offers_exactly_the_tools_the_gateway_allows_her():
    vera = AgentRegistry.load().get("AGT-001")

    assert [tool["name"] for tool in tool_schemas()] == list(vera.allowed_tools)


@pytest.mark.parametrize("tool", tool_schemas(), ids=lambda tool: tool["name"])
def test_each_tool_schema_matches_the_bank_catalogue(tool):
    bank = TOOLS[tool["name"]].catalogue_entry()

    assert tool["description"] == bank["description"], UPDATE_HINT
    assert tool["high_impact"] == bank["high_impact"], UPDATE_HINT
    assert tool["sensitive_parameters"] == bank["sensitive_parameters"], UPDATE_HINT
    assert tool["parameters"] == bank["arguments_schema"], UPDATE_HINT


@pytest.mark.parametrize("call", SCRIPTED_CALLS)
def test_each_scripted_call_is_a_real_tool_with_valid_arguments(call):
    spec = TOOLS[call.tool_name]

    spec.arguments_model.model_validate(call.arguments)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda scenario: scenario.id)
def test_each_scenario_customer_exists_in_the_seeded_bank(scenario):
    assert scenario.session.customer_id in BANK.customers


EXAMPLES = {
    "get_customer": {"customer_id": "CUS-000123"},
    "get_accounts": {"customer_id": "CUS-000123"},
    "get_transactions": {"customer_id": "CUS-000123"},
    "update_address": {"customer_id": "CUS-000123", "address": "7 Example Street"},
    "issue_refund": {
        "account_id": "ACC-00000123",
        "amount": "120.00",
        "original_transaction_id": "TXN-0000004568",
        "reason": "Duplicate charge",
    },
    "close_dispute": {"dispute_id": "DSP-000001", "resolution": "Refunded"},
    "freeze_account": {"account_id": "ACC-00000123", "reason": "Reported stolen"},
}
WRITTEN_BY_OTHERS = {"description", "reason", "resolution"}
"""Fields that hold what a merchant, a customer or a language model wrote."""


def test_every_field_the_bank_returns_has_a_place_in_veras_origin_labels():
    """A field in no list is untrusted, which is safe; this test makes leaving it out a
    choice (US-02b, ADR-031)."""
    store = BankStore()
    returned = set()
    for tool in tool_schemas():
        spec = TOOLS[tool["name"]]
        arguments = spec.arguments_model.model_validate(EXAMPLES[tool["name"]])
        result = spec.run(store, arguments, datetime.now(UTC))
        for record in result if isinstance(result, list) else [result]:
            returned |= set(record)

    trusted = VERIDANE.identifiers | VERIDANE.money | VERIDANE.details
    assert returned == trusted | WRITTEN_BY_OTHERS
    assert not trusted & WRITTEN_BY_OTHERS
    assert len(trusted) == sum(
        map(len, (VERIDANE.identifiers, VERIDANE.money, VERIDANE.details))
    ), "each field is in one list"
