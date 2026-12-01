"""Passwords are kept only as salted scrypt hashes."""

import pytest

from approval_service.passwords import (
    COST,
    hash_password,
    verify_nobody,
    verify_password,
)


def test_a_hash_matches_its_own_password_only():
    stored = hash_password("correct horse battery")

    assert verify_password("correct horse battery", stored)
    assert not verify_password("correct horse batterY", stored)
    assert not verify_password("", stored)


def test_the_same_password_gets_a_different_salt_each_time():
    first, second = hash_password("same password"), hash_password("same password")

    assert first != second
    assert verify_password("same password", first)
    assert verify_password("same password", second)


def test_a_hash_records_its_scheme_and_cost_and_hides_the_password():
    stored = hash_password("correct horse battery")

    scheme, cost, block_size, parallelism, salt, digest = stored.split("$")
    assert (scheme, int(cost), int(block_size), int(parallelism)) == (
        "scrypt",
        COST,
        8,
        1,
    )
    assert COST >= 2**14
    assert "correct" not in stored
    assert salt and digest


@pytest.mark.parametrize(
    "stored",
    [
        "",
        "plain-text-password",
        "bcrypt$16384$8$1$AAAAAAAAAAAAAAAAAAAAAA$" + "A" * 43,
        "scrypt$16384$8$1$AAAA",
        "scrypt$lots$8$1$AAAAAAAAAAAAAAAAAAAAAA$" + "A" * 43,
        "scrypt$1000$8$1$AAAAAAAAAAAAAAAAAAAAAA$" + "A" * 43,
        "scrypt$1048576$16$1$AAAAAAAAAAAAAAAAAAAAAA$" + "A" * 43,
        "scrypt$16384$8$1$AAAA$" + "A" * 43,
        "scrypt$16384$8$1$AAAAAAAAAAAAAAAAAAAAAA$AAAA",
        "scrypt$16384$8$1$!!!!$" + "A" * 43,
    ],
)
def test_a_hash_that_cannot_be_read_never_matches(stored):
    assert not verify_password("anything", stored)


def test_checking_a_staff_id_that_does_not_exist_still_does_the_work():
    verify_nobody("any password")
