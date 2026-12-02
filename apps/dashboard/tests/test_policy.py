"""The policy sections shown to approvers match what the explanation service cites."""

import pytest

from dashboard.config import default_policy_dir
from dashboard.policy import PolicyError, load_policy
from rag_service import corpus

FOLDER = default_policy_dir()


@pytest.fixture(scope="module")
def library():
    return load_policy(FOLDER)


def test_every_section_reads_as_the_explanation_service_reads_it(library):
    expected = corpus.load(FOLDER).sections
    assert list(library.sections) == [section.section_id for section in expected]
    for section in expected:
        shown = library.sections[section.section_id]
        assert (shown.title, shown.text, shown.document_title) == (
            section.title,
            section.text,
            section.document_title,
        )


def test_the_supporting_sections_are_the_readme_answer_key(library):
    expected = {
        (code.value, decision.value): ids
        for (code, decision), ids in corpus.answer_key(FOLDER).items()
    }
    assert library.supporting == expected


def test_a_held_refund_shows_the_refund_sections(library):
    shown = library.for_reasons(["REFUND_OVER_LIMIT"], "HUMAN_REVIEW")
    assert [section.section_id for section in shown] == ["RAP-3.3", "RAP-4.1"]


def test_sections_are_listed_once_in_the_order_given(library):
    shown = library.cited(["RAP-4.1", "RAP-3.3", "RAP-4.1", "XYZ-9.9"])
    assert [section.section_id for section in shown] == ["RAP-4.1", "RAP-3.3"]


def test_a_reason_without_sections_shows_none(library):
    assert library.for_reasons(["WITHIN_POLICY"], "HUMAN_REVIEW") == []


def test_a_folder_without_documents_is_refused(tmp_path):
    with pytest.raises(PolicyError, match="no policy documents"):
        load_policy(tmp_path)


def test_a_readme_without_the_answer_key_is_refused(tmp_path):
    (tmp_path / "RAP.md").write_text("# Refunds\n\n### RAP-1.1 Scope\n\nText.\n")
    (tmp_path / "README.md").write_text("# Policies\n")
    with pytest.raises(PolicyError, match="no table of supporting sections"):
        load_policy(tmp_path)
