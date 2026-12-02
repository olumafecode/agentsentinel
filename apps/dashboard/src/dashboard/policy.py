"""The bank policy sections an approver reads before deciding (RAP-4.2).

The documents in data/policy-documents have a fixed format (its README): citable
sections are level-3 headings that start with their ID, such as
``### RAP-3.3 Refunds above the automatic limit need approval``. The README's table
"Which sections support which decision" says which sections apply to each reason
code. The dashboard shows the sections the action's explanation cited, or, until
there is one, the sections that table gives for the action's reasons.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

README = "README.md"
_TITLE = re.compile(r"^# (?P<title>.+?)\s*$")
_HEADING = re.compile(r"^#{1,3} ")
_SECTION = re.compile(r"^### (?P<id>[A-Z]{3}-\d+\.\d+) (?P<title>.+?)\s*$")
_KEY_ROW = re.compile(
    r"^\| `(?P<code>[A-Z_]+)` \| (?P<decisions>[A-Z_ or]+?) \| (?P<ids>[A-Z0-9., -]+?) \|$"
)


class PolicyError(ValueError):
    """The policy documents do not follow the format the dashboard relies on."""


@dataclass(frozen=True)
class PolicySection:
    section_id: str
    title: str
    text: str
    document_title: str


@dataclass(frozen=True)
class PolicyLibrary:
    sections: dict[str, PolicySection]
    supporting: dict[tuple[str, str], tuple[str, ...]]
    """Section IDs by (reason code, decision), from the README's table."""

    def cited(self, section_ids: Iterable[str]) -> list[PolicySection]:
        """The sections with these IDs, in that order, leaving out unknown ones."""
        return [
            self.sections[i] for i in dict.fromkeys(section_ids) if i in self.sections
        ]

    def for_reasons(self, reasons: Iterable[str], decision: str) -> list[PolicySection]:
        """The sections that apply to these reason codes under ``decision``."""
        ids: list[str] = []
        for reason in reasons:
            ids.extend(self.supporting.get((reason, decision), ()))
        return self.cited(ids)


def load_policy(folder: Path) -> PolicyLibrary:
    paths = sorted(path for path in folder.glob("*.md") if path.name != README)
    if not paths:
        raise PolicyError(f"no policy documents in {folder}")
    sections: dict[str, PolicySection] = {}
    for path in paths:
        for section in _sections(path.read_text(encoding="utf-8")):
            sections[section.section_id] = section
    supporting = _answer_key((folder / README).read_text(encoding="utf-8"))
    if not supporting:
        raise PolicyError(f"{folder / README} has no table of supporting sections")
    return PolicyLibrary(sections=sections, supporting=supporting)


def _sections(text: str) -> list[PolicySection]:
    lines = text.splitlines()
    title = next((m["title"] for m in map(_TITLE.match, lines) if m), "Policy")
    found: list[PolicySection] = []
    current: re.Match[str] | None = None
    body: list[str] = []

    def close() -> None:
        if current is not None:
            found.append(
                PolicySection(
                    section_id=current["id"],
                    title=current["title"],
                    text="\n".join(body).strip(),
                    document_title=title,
                )
            )

    for line in lines:
        if _HEADING.match(line):
            close()
            current, body = _SECTION.match(line), []
        elif current is not None:
            body.append(line)
    close()
    return found


def _answer_key(text: str) -> dict[tuple[str, str], tuple[str, ...]]:
    key: dict[tuple[str, str], tuple[str, ...]] = {}
    for line in text.splitlines():
        match = _KEY_ROW.match(line)
        if match is None:
            continue
        ids = tuple(part.strip() for part in match["ids"].split(","))
        for decision in match["decisions"].split(" or "):
            key[(match["code"], decision.strip())] = ids
    return key
