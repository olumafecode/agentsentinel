"""The policy documents as citable sections (US-06a.2)."""

import pytest

from rag_service import corpus
from rag_service.corpus import CorpusError
from sentinel_contracts import Decision, ReasonCode

DOCUMENT = """# Test Policy

| | |
|---|---|
| Document ID | TST |
| Version | 1.2 |

Introduction that belongs to no section.

## 1. First part

### TST-1.1 A rule

The first rule.

| Column | Value |
|---|---|
| a | b |

### TST-1.2 Old rule

Withdrawn in version 1.2.

## 2. Second part

### TST-2.1 Another rule

The second rule.
"""


def test_every_document_becomes_its_sections(policies, written):
    ids = [section.section_id for section in policies.sections]

    assert {section.document_id for section in policies.sections} == {
        "AAP",
        "CDA",
        "IRS",
        "RAP",
    }
    assert len(ids) == len(set(ids)) == written["sections"]
    assert all(section.text for section in policies.sections)


def test_a_section_keeps_its_heading_and_text(policies, written):
    section = policies.by_id()["RAP-3.3"]

    assert section.title == "Refunds above the automatic limit need approval"
    assert section.document_title == "Refund Authorization Policy"
    assert section.part == "3. Amounts and limits"
    assert section.passage().startswith(
        f"Refund Authorization Policy (RAP version {written['versions']['RAP']}), "
        "3. Amounts and limits, RAP-3.3 Refunds above the automatic limit need approval\n"
    )
    assert "200.00 USD" in section.text


def test_a_document_is_split_at_its_section_headings():
    sections = corpus.parse(DOCUMENT)

    assert [(s.section_id, s.part, s.version) for s in sections] == [
        ("TST-1.1", "1. First part", "1.2"),
        ("TST-1.2", "1. First part", "1.2"),
        ("TST-2.1", "2. Second part", "1.2"),
    ]
    assert (
        sections[0].text
        == "The first rule.\n\n| Column | Value |\n|---|---|\n| a | b |"
    )


def test_a_withdrawn_section_keeps_its_id_but_is_not_citable(tmp_path):
    (tmp_path / "test.md").write_text(DOCUMENT, encoding="utf-8")

    loaded = corpus.load(tmp_path)

    assert "TST-1.2" in loaded.by_id()
    assert [s.section_id for s in loaded.citable] == ["TST-1.1", "TST-2.1"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda text: text.replace("| Version | 1.2 |\n", ""), "no title, document ID"),
        (lambda text: text.replace("### TST-2.1", "### TST-1.9"), "outside its part"),
        (lambda text: text.replace("### TST-2.1", "### ABC-2.1"), "not a TST ID"),
        (lambda text: text.replace("The second rule.", ""), "TST-2.1 is empty"),
        (lambda text: text.split("## 1.")[0], "has no sections"),
    ],
)
def test_a_document_out_of_format_is_refused(change, message):
    with pytest.raises(CorpusError, match=message):
        corpus.parse(change(DOCUMENT))


def test_a_section_id_used_twice_is_refused(tmp_path):
    (tmp_path / "a.md").write_text(DOCUMENT, encoding="utf-8")
    (tmp_path / "b.md").write_text(DOCUMENT, encoding="utf-8")

    with pytest.raises(CorpusError, match="TST-1.1 appears twice"):
        corpus.load(tmp_path)


def test_a_folder_without_documents_is_refused(tmp_path):
    (tmp_path / "README.md").write_text("# Not a policy\n", encoding="utf-8")

    with pytest.raises(CorpusError, match="no policy documents"):
        corpus.load(tmp_path)


def test_the_checksum_changes_with_any_word_and_only_then(tmp_path):
    before = corpus.checksum(corpus.parse(DOCUMENT))
    again = corpus.checksum(corpus.parse(DOCUMENT))
    after = corpus.checksum(corpus.parse(DOCUMENT.replace("first rule", "first rules")))

    assert before == again != after


def test_the_answer_key_covers_every_reason_that_needs_an_explanation(key):
    covered = {code for code, _ in key}

    assert covered == set(ReasonCode) - {ReasonCode.WITHIN_POLICY}


def test_the_answer_key_cites_only_citable_sections(key, policies):
    citable = {section.section_id for section in policies.citable}

    assert {section for sections in key.values() for section in sections} <= citable


def test_a_row_for_two_decisions_counts_for_each(key):
    assert (
        key[(ReasonCode.HIGH_RISK, Decision.BLOCK)]
        == key[(ReasonCode.HIGH_RISK, Decision.HUMAN_REVIEW)]
    )
    assert key[(ReasonCode.REFUND_OVER_LIMIT, Decision.HUMAN_REVIEW)] == (
        "RAP-3.3",
        "RAP-4.1",
    )
    assert key[(ReasonCode.REFUND_OVER_LIMIT, Decision.BLOCK)] == ("RAP-3.4",)


def test_a_folder_without_the_table_is_refused(tmp_path):
    (tmp_path / "README.md").write_text("# Policies\n", encoding="utf-8")

    with pytest.raises(CorpusError, match="no table of supporting sections"):
        corpus.answer_key(tmp_path)
