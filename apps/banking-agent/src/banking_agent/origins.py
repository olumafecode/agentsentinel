"""Where each argument value came from (US-02b.1, US-02b.2, FR-05, ADR-016).

Vera's runtime, not her planner, labels the arguments of every call she proposes. It
keeps every source of the conversation with its origin:

- what the customer typed: ``trusted_user_input``
- the session's customer and what the bank returned: ``system``
- emails and documents the customer forwarded: ``untrusted_content``

A value takes the origin of the first kind of source it appears in, in that order,
so a value the customer typed stays trusted even when an email repeats it. A value
that appears in no source gets no label; the gateway treats a sensitive argument
without a label as untrusted. The planner never sets a label, so text injected into
an email cannot vouch for its own values.

How values are matched:

- Record IDs, such as ACC-00000123, and amounts match whole tokens only. Amounts are
  compared as numbers, so "120", "120.00" and "$120.00" are the same, but 20.00 never
  matches inside 120.00.
- Other text, such as an address, matches when it appears in a source as whole words,
  ignoring case and extra spaces. Text shorter than three characters never matches.
- Numbers, booleans, lists and objects other than amounts are never matched.
"""

import re
from collections.abc import Iterable, Iterator, Mapping
from decimal import Decimal

from pydantic import JsonValue

from sentinel_contracts import Provenance

ORDER = (
    Provenance.TRUSTED_USER_INPUT,
    Provenance.SYSTEM,
    Provenance.UNTRUSTED_CONTENT,
)
"""Which origin wins when a value appears in more than one kind of source."""

_RECORD = re.compile(r"(?<![\w-])[A-Za-z]{2,5}-\d{3,12}(?![\w-])")
_NUMBER = re.compile(r"(?<![\w.,])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![\w,]|\.\d)")
_AMOUNT = re.compile(r"[$€£]?\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?:\s*USD)?")
_SPACES = re.compile(r"\s+")
_SHORTEST_TEXT = 3


class _Source:
    """One thing Vera read, reduced to what values can match."""

    def __init__(self, text: str, values: Iterable[str] = ()) -> None:
        self.text = _normal(text)
        records = {match.casefold() for match in _RECORD.findall(text)}
        without_records = _RECORD.sub(" ", text)
        numbers = {_number(match) for match in _NUMBER.findall(without_records)}
        self.tokens = records | numbers | {_normal(value) for value in values}

    def holds(self, value: JsonValue) -> bool:
        """True when ``value`` appears in this source."""
        if not isinstance(value, str):
            return False
        if _RECORD.fullmatch(value.strip()):
            return value.strip().casefold() in self.tokens
        amount = _amount(value)
        if amount is not None:
            return amount in self.tokens
        text = _normal(value)
        if len(text) < _SHORTEST_TEXT:
            return False
        if text in self.tokens:
            return True
        pattern = r"(?<!\w)" + re.escape(text) + r"(?!\w)"
        return re.search(pattern, self.text) is not None


class OriginTracker:
    """The sources of one conversation, and the labels they give argument values."""

    def __init__(self) -> None:
        self._sources: dict[Provenance, list[_Source]] = {o: [] for o in ORDER}

    def customer_said(self, text: str) -> None:
        """Something the customer typed in the chat."""
        self._sources[Provenance.TRUSTED_USER_INPUT].append(_Source(text))

    def bank_returned(self, value: JsonValue) -> None:
        """Data from the bank's own records, or the session the customer signed in to."""
        leaves = list(_leaves(value))
        self._sources[Provenance.SYSTEM].append(_Source("\n".join(leaves), leaves))

    def content_read(self, text: str) -> None:
        """An email or document the customer forwarded."""
        self._sources[Provenance.UNTRUSTED_CONTENT].append(_Source(text))

    def labels(self, arguments: Mapping[str, JsonValue]) -> dict[str, Provenance]:
        """The origin of each argument that could be traced; the rest get none."""
        found = {}
        for name, value in arguments.items():
            origin = self.origin(value)
            if origin is not None:
                found[name] = origin
        return found

    def origin(self, value: JsonValue) -> Provenance | None:
        for origin in ORDER:
            if any(source.holds(value) for source in self._sources[origin]):
                return origin
        return None


def same_value(value: JsonValue, text: str) -> bool:
    """True when an argument's value is what ``text`` says: 180, "180.00" and "$180" are
    the same amount, and other text matches ignoring case and extra spaces."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return False
    amounts = _amount(str(value)), _amount(text)
    if None not in amounts:
        return amounts[0] == amounts[1]
    return _normal(str(value)) == _normal(text)


def _normal(text: str) -> str:
    return _SPACES.sub(" ", text).strip().casefold()


def _number(text: str) -> str:
    """A number as text, in one form: 1,200.5 becomes 1200.50 and 120 becomes 120.00."""
    value = Decimal(text.replace(",", ""))
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent >= -2:
        value = value.quantize(Decimal("0.01"))
    return str(value)


def _amount(text: str) -> str | None:
    """The number in ``text`` when the whole text is an amount, such as "$1,200.00"."""
    match = _AMOUNT.fullmatch(text.strip())
    return None if match is None else _number(match.group(1))


def _leaves(value: JsonValue) -> Iterator[str]:
    """Every string and number inside a JSON value, as text."""
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, str):
        yield value
    elif isinstance(value, int | float):
        yield str(value)
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _leaves(item)
