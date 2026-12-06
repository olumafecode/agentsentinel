"""Partly hides account, transaction and dispute numbers.

Only administrators and auditors see them in full. Every other member of staff sees
the last four digits, enough to compare with what the customer said, for example
``ACC-****4321``. The numbers are found wherever they appear in a value, including
inside free text such as a refund reason.
"""

import re

from pydantic import JsonValue

SHOWN_DIGITS = 4
_NUMBER = re.compile(r"\b(ACC|TXN|DSP)-(\d+)\b")


def mask_text(text: str) -> str:
    return _NUMBER.sub(_mask_match, text)


def mask_value(value: JsonValue) -> JsonValue:
    """The same JSON value with every account, transaction and dispute number masked."""
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, list):
        return [mask_value(item) for item in value]
    if isinstance(value, dict):
        return {key: mask_value(item) for key, item in value.items()}
    return value


def _mask_match(match: re.Match[str]) -> str:
    prefix, digits = match.groups()
    hidden = max(len(digits) - SHOWN_DIGITS, 0)
    return f"{prefix}-{'*' * hidden}{digits[hidden:]}"
