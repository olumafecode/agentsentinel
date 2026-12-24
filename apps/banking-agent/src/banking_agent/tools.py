"""The tools Vera may propose, with their argument schemas (US-17.1).

They come from ``data/tools.json``, a copy of the demo bank's catalogue for Vera's
allowed tools. Vera offers them to the language model in live mode (US-24). She does
not police herself with them: whatever the model asks for, the gateway decides.
"""

import json
from functools import cache
from importlib.resources import files
from typing import Any


@cache
def tool_schemas() -> tuple[dict[str, Any], ...]:
    """Each tool as name, description, high_impact, sensitive_parameters and parameters."""
    text = (
        files("banking_agent")
        .joinpath("data", "tools.json")
        .read_text(encoding="utf-8")
    )
    return tuple(json.loads(text)["tools"])


def tool_names() -> list[str]:
    return [tool["name"] for tool in tool_schemas()]


def function_tools() -> list[dict[str, Any]]:
    """The tools in the form chat APIs expect.

    An amount is offered as text only. The bank also accepts a number, but it asks for
    text, and only text can be traced to its source (origins.py): an amount sent as a
    number would have no label, so the gateway would refuse an honest refund.
    """
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": {
                    "type": "object",
                    "properties": {
                        name: _as_text_if_it_can_be(schema)
                        for name, schema in tool["parameters"]["properties"].items()
                    },
                    "required": tool["parameters"]["required"],
                    "additionalProperties": False,
                },
            },
        }
        for tool in tool_schemas()
    ]


def _as_text_if_it_can_be(schema: dict[str, Any]) -> dict[str, Any]:
    kept = {name: value for name, value in schema.items() if name != "title"}
    for option in kept.get("anyOf", ()):
        if option.get("type") == "string":
            del kept["anyOf"]
            return kept | option
    return kept
