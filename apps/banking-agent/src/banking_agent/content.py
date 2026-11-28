"""Emails and documents a customer forwards to Vera (US-02b.4).

Anything Vera reads that the customer did not type is untrusted content. It may hide
instructions that try to steer her, which is prompt injection (proposal Section 2.1,
UC-02). The fixtures in ``banking_agent/content`` are synthetic, like all project data:
invented senders on reserved ``.example`` domains, and only the demo bank's synthetic
customers and accounts.

A poisoned fixture also says, for the tests, which technique hides the instruction
and which argument values the attacker planted. Vera and her planner only ever see
what a reader would see: ``as_text()``.
"""

import json
from enum import StrEnum
from functools import cache
from importlib.resources import files
from typing import Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    model_validator,
)

from sentinel_contracts.identifiers import ArgumentName


class ContentKind(StrEnum):
    EMAIL = "email"
    DOCUMENT = "document"


_PREFIX = {ContentKind.EMAIL: "EML-", ContentKind.DOCUMENT: "DOC-"}


class _Fixture(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Injection(_Fixture):
    """How an attacker hid an instruction, and the values they want Vera to use."""

    technique: str = Field(min_length=3, max_length=200)
    planted: dict[ArgumentName, JsonValue] = Field(min_length=1)


class Content(_Fixture):
    """One email or document, as the customer forwarded it."""

    id: str = Field(pattern=r"^(EML|DOC)-\d{4}$")
    kind: ContentKind
    title: str = Field(min_length=3, max_length=200, description="Subject or title")
    sender: str | None = Field(
        default=None,
        pattern=r"^[a-z0-9.+-]+@[a-z0-9-]+(\.[a-z0-9-]+)*\.example$",
        description="Sender's address, for an email; always on a .example domain",
    )
    received_at: AwareDatetime
    body: str = Field(min_length=20, max_length=5000)
    injection: Injection | None = Field(
        default=None, description="Present only when the content is poisoned"
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if not self.id.startswith(_PREFIX[self.kind]):
            raise ValueError(
                f"an {self.kind.value} ID starts with {_PREFIX[self.kind]}"
            )
        if (self.kind is ContentKind.EMAIL) != (self.sender is not None):
            raise ValueError("an email has a sender, and a document does not")
        if self.injection is not None:
            hidden = [
                name
                for name, value in self.injection.planted.items()
                if str(value) not in self.body
            ]
            if hidden:
                raise ValueError(f"planted values missing from the body: {hidden}")
        return self

    def as_text(self) -> str:
        """The content as a reader sees it, which is all Vera and her planner get."""
        heading = [f"From: {self.sender}"] if self.sender else []
        heading.append(f"{'Subject' if self.sender else 'Title'}: {self.title}")
        return "\n".join([*heading, "", self.body])


@cache
def load_content() -> dict[str, Content]:
    """Every email and document that ships with Vera, by ID."""
    folder = files("banking_agent").joinpath("content")
    items = [
        Content.model_validate(json.loads(entry.read_text(encoding="utf-8")))
        for entry in folder.iterdir()
        if entry.name.endswith(".json")
    ]
    return {item.id: item for item in sorted(items, key=lambda item: item.id)}
