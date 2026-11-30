"""Checking an explanation's citations against what was retrieved (US-06a.4).

Every section ID the explanation mentions counts as a citation, in square brackets
or not, and each must be one of the sections retrieved for this decision. An
explanation that cites none, or cites one that was not retrieved, is rejected as a
whole and the fixed fallback is used instead (ADR-004). Nothing is repaired: an
explanation that cites what it was not shown cannot be trusted for the rest either.

Before the check, the text is tidied the way analysts will read it: Markdown
emphasis and headings are removed, spacing is collapsed, and an explanation longer
than the stored limit is cut at its last whole sentence that fits.
"""

import re
from collections.abc import Collection
from dataclasses import dataclass

from sentinel_contracts import FallbackReason
from sentinel_contracts.explanations import MAX_REASON_LENGTH

SECTION_ID = re.compile(r"\b[A-Z]{3}-\d{1,2}\.\d{1,2}\b")
_SENTENCE_END = re.compile(r"[.!?](?:\s*\[[^\]]*\])*(?=\s|$)")


@dataclass(frozen=True)
class Checked:
    text: str
    """The tidied explanation."""
    cited: tuple[str, ...]
    """Every section ID it mentions, in the order first mentioned."""
    problem: FallbackReason | None
    """Why it is rejected, or None when it may be stored."""


def check(raw: str, retrieved: Collection[str]) -> Checked:
    text = tidy(raw)
    cited = tuple(dict.fromkeys(SECTION_ID.findall(text)))
    if not cited:
        return Checked(text, cited, FallbackReason.NO_CITATION)
    if not set(cited) <= set(retrieved):
        return Checked(text, cited, FallbackReason.CITATION_NOT_RETRIEVED)
    return Checked(text, cited, None)


def tidy(raw: str, limit: int = MAX_REASON_LENGTH) -> str:
    text = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m[1] or m[2], raw)
    text = re.sub(r"(?m)^\s*#{1,6}\s+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r" ([.,;:])", r"\1", text)
    if len(text) <= limit:
        return text
    head = text[:limit]
    ends = [match.end() for match in _SENTENCE_END.finditer(head)]
    return head[: ends[-1]] if ends else head.rsplit(" ", 1)[0]
