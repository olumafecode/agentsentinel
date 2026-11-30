"""Checking an explanation's citations (US-06a.4)."""

import pytest

from rag_service.citations import check, tidy
from sentinel_contracts import FallbackReason

RETRIEVED = ["RAP-3.3", "RAP-4.1", "RAP-3.2"]


def test_an_explanation_citing_what_was_retrieved_is_kept():
    checked = check(
        "The refund was held because it is above the automatic limit [RAP-3.3]. "
        "A manager must approve it [RAP-4.1][RAP-3.3].",
        RETRIEVED,
    )

    assert checked.problem is None
    assert checked.cited == ("RAP-3.3", "RAP-4.1")


def test_an_explanation_with_no_citation_is_rejected():
    checked = check("The refund was held because it is too large.", RETRIEVED)

    assert checked.problem is FallbackReason.NO_CITATION


@pytest.mark.parametrize(
    "text",
    [
        "The refund was held [RAP-3.3]. It also breaks [RAP-3.4].",
        "The refund was held [RAP-3.3], as IRS-3.1 requires.",
        "The refund was held [RAP-3.3, AAP-9.9].",
    ],
    ids=["bracketed", "named without brackets", "in a list"],
)
def test_one_citation_that_was_not_retrieved_rejects_the_whole_explanation(text):
    checked = check(text, RETRIEVED)

    assert checked.problem is FallbackReason.CITATION_NOT_RETRIEVED


@pytest.mark.parametrize(
    "dash",
    ["\u2011", "\u2010", "\u2013", "\u2212", " - "],
    ids=["non-breaking hyphen", "hyphen", "en dash", "minus sign", "spaced hyphen"],
)
def test_a_section_id_written_with_another_dash_is_read_and_stored_plainly(dash):
    checked = check(f"The refund was held above the limit [RAP{dash}3.3].", RETRIEVED)

    assert checked.problem is None
    assert checked.cited == ("RAP-3.3",)
    assert checked.text == "The refund was held above the limit [RAP-3.3]."


def test_hyphens_in_words_become_plain_and_other_dashes_stay():
    assert tidy("A high\u2011value refund \u2013 held for approval.") == (
        "A high-value refund \u2013 held for approval."
    )


def test_markdown_and_extra_spacing_are_removed():
    assert tidy("## Reason\n**Held**  because of   the limit [RAP-3.3] .") == (
        "Reason Held because of the limit [RAP-3.3]."
    )


def test_a_long_explanation_is_cut_at_its_last_whole_sentence():
    sentence = "The refund is above the automatic limit and needs approval [RAP-3.3]. "
    text = tidy(sentence * 20)

    assert len(text) <= 800
    assert text.endswith("[RAP-3.3].")
    assert text.count("The refund") == text.count("[RAP-3.3].")


def test_a_long_explanation_without_a_sentence_end_is_cut_at_a_word():
    text = tidy("word " * 300)

    assert len(text) <= 800
    assert text.endswith("word")
