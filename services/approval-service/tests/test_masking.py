"""Staff other than administrators see account, transaction and dispute numbers in
part only."""

from approval_service.masking import mask_text, mask_value


def test_only_the_last_four_digits_are_shown():
    assert mask_text("ACC-00001234") == "ACC-****1234"
    assert mask_text("TXN-0000000042") == "TXN-******0042"
    assert mask_text("DSP-000777") == "DSP-**0777"


def test_numbers_inside_free_text_are_masked_and_other_text_is_kept():
    assert (
        mask_text("Refund of TXN-0000000042 to ACC-00001234, customer CUS-000123")
        == "Refund of TXN-******0042 to ACC-****1234, customer CUS-000123"
    )
    assert (
        mask_text("No numbers here, only 450.00 USD")
        == "No numbers here, only 450.00 USD"
    )


def test_masking_twice_changes_nothing_more():
    once = mask_text("ACC-00001234")

    assert mask_text(once) == once


def test_every_string_in_a_json_value_is_masked():
    value = {
        "account_id": "ACC-00001234",
        "amount": "450.00",
        "limit": 20,
        "flags": [True, None, "TXN-0000000042"],
        "nested": {"dispute": "DSP-000777"},
    }

    assert mask_value(value) == {
        "account_id": "ACC-****1234",
        "amount": "450.00",
        "limit": 20,
        "flags": [True, None, "TXN-******0042"],
        "nested": {"dispute": "DSP-**0777"},
    }
