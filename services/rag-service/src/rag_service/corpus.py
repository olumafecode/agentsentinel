"""The bank policy documents, split into citable sections (US-06a.2).

The documents in data/policy-documents follow a fixed format (its README): a title,
a table with the document's ID and version, numbered parts as level-2 headings, and
citable sections as level-3 headings that start with their ID, such as
``### RAP-3.3 Refunds above the automatic limit need approval``. Each section
becomes one passage to retrieve and cite. The sections are short, a few paragraphs
or a table, so none is split further.

The README's table "Which sections support which decision" is the answer key that
the citation sample of NFR-07 is marked against. Retrieval never reads it, so that
the sample measures what retrieval finds. Only the fixed fallback explanation uses
it (ADR-019).
"""

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from sentinel_contracts import Decision, ReasonCode

README = "README.md"
WITHDRAWN = re.compile(r"^Withdrawn in version \d+\.\d+\.")
_TITLE = re.compile(r"^# (?P<title>.+?)\s*$")
_FIELD = re.compile(r"^\| (?P<name>Document ID|Version) \| (?P<value>[^|]+?) \|$")
_PART = re.compile(r"^## (?P<number>\d+)\. (?P<title>.+?)\s*$")
_SECTION = re.compile(r"^### (?P<id>[A-Z]{3}-(?P<part>\d+)\.\d+) (?P<title>.+?)\s*$")
_KEY_ROW = re.compile(
    r"^\| `(?P<code>[A-Z_]+)` \| (?P<decisions>[A-Z_ or]+?) \| (?P<ids>[A-Z0-9., -]+?) \|$"
)


class CorpusError(ValueError):
    """A policy document does not follow the format the service relies on."""


@dataclass(frozen=True)
class Section:
    """One citable section of a policy document."""

    section_id: str
    title: str
    text: str
    document_id: str
    document_title: str
    version: str
    part: str
    """The numbered part it belongs to, such as "3. Amounts and limits"."""

    @property
    def withdrawn(self) -> bool:
        """A withdrawn section keeps its ID but is never retrieved or cited."""
        return bool(WITHDRAWN.match(self.text))

    @property
    def heading(self) -> str:
        """What the section is about, as embedded and shown to the language model."""
        return (
            f"{self.document_title} ({self.document_id} version {self.version}), "
            f"{self.part}, {self.section_id} {self.title}"
        )

    def passage(self) -> str:
        """The text that is embedded and searched: the heading, then the section."""
        return f"{self.heading}\n{self.text}"


@dataclass(frozen=True)
class Corpus:
    sections: tuple[Section, ...]
    """Every section of every document, in document and section order."""
    sha256: str
    """Checksum of the sections' IDs, versions, titles and text."""

    def by_id(self) -> dict[str, Section]:
        return {section.section_id: section for section in self.sections}

    @property
    def citable(self) -> tuple[Section, ...]:
        return tuple(section for section in self.sections if not section.withdrawn)


def load(folder: Path) -> Corpus:
    """Read every policy document in ``folder``. The README is not a document."""
    paths = sorted(p for p in folder.glob("*.md") if p.name != README)
    if not paths:
        raise CorpusError(f"no policy documents in {folder}")
    sections: list[Section] = []
    for path in paths:
        sections.extend(parse(path.read_text(encoding="utf-8"), source=path.name))
    seen: set[str] = set()
    for section in sections:
        if section.section_id in seen:
            raise CorpusError(f"section {section.section_id} appears twice")
        seen.add(section.section_id)
    return Corpus(sections=tuple(sections), sha256=checksum(sections))


def parse(text: str, *, source: str = "document") -> list[Section]:
    """The sections of one policy document."""
    lines = text.splitlines()
    title = next((m["title"] for m in map(_TITLE.match, lines) if m), None)
    fields = {m["name"]: m["value"] for m in map(_FIELD.match, lines) if m}
    if title is None or set(fields) != {"Document ID", "Version"}:
        raise CorpusError(f"{source} has no title, document ID or version")
    document_id, version = fields["Document ID"], fields["Version"]

    sections: list[Section] = []
    part: tuple[str, str] | None = None
    current: tuple[re.Match[str], tuple[str, str]] | None = None
    body: list[str] = []

    def close() -> None:
        if current is None:
            return
        match, (number, part_title) = current
        content = "\n".join(body).strip()
        if not content:
            raise CorpusError(f"{source}: section {match['id']} is empty")
        sections.append(
            Section(
                section_id=match["id"],
                title=match["title"],
                text=content,
                document_id=document_id,
                document_title=title,
                version=version,
                part=f"{number}. {part_title}",
            )
        )

    for line in lines:
        if heading := _PART.match(line):
            close()
            current, body = None, []
            part = (heading["number"], heading["title"])
        elif heading := _SECTION.match(line):
            close()
            body = []
            if part is None or heading["part"] != part[0]:
                raise CorpusError(f"{source}: {heading['id']} is outside its part")
            if not heading["id"].startswith(f"{document_id}-"):
                raise CorpusError(
                    f"{source}: {heading['id']} is not a {document_id} ID"
                )
            current = (heading, part)
        elif current is not None:
            body.append(line)
    close()
    if not sections:
        raise CorpusError(f"{source} has no sections")
    return sections


def checksum(sections: Iterable[Section]) -> str:
    """The same sections always give the same checksum, wherever they were read."""
    canonical = json.dumps(
        [asdict(s) for s in sections], sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


AnswerKey = Mapping[tuple[ReasonCode, Decision], tuple[str, ...]]


def answer_key(folder: Path) -> AnswerKey:
    """The README's table of the sections that support each reason code and decision."""
    key: dict[tuple[ReasonCode, Decision], tuple[str, ...]] = {}
    text = (folder / README).read_text(encoding="utf-8")
    for line in text.splitlines():
        match = _KEY_ROW.match(line)
        if match is None:
            continue
        ids = tuple(part.strip() for part in match["ids"].split(","))
        for decision in match["decisions"].split(" or "):
            key[(ReasonCode(match["code"]), Decision(decision.strip()))] = ids
    if not key:
        raise CorpusError(f"{folder / README} has no table of supporting sections")
    return key
