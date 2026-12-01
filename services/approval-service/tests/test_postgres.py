"""The approvals schema protects its records even from someone who connects to the
database directly."""

from datetime import timedelta

import psycopg
import pytest

from approval_service.migrate import migrate, pending_migrations
from approval_service.postgres import PostgresStore
from approval_service.staff import SEED_STAFF, seed
from approval_service.store import RequestQuery

PASSWORDS = {
    person.staff_id: f"{person.staff_id.lower()}-password" for person in SEED_STAFF
}
MAKER = SEED_STAFF[0].staff_id


@pytest.fixture
def stored(migrated, make_action, clock):
    """A database with the seeded staff and one held refund the maker passed on."""
    store = PostgresStore.connect(migrated.service_url, wait=True)
    seed(store, PASSWORDS, now=clock())
    held, _ = store.add_request(
        make_action(), created_at=clock(), expires_at=clock() + timedelta(hours=1)
    )
    with migrated.service() as conn:
        conn.execute(
            "UPDATE approvals.requests SET status = 'pending_approval', maker_id = %s,"
            " maker_decision = 'proceed', maker_comment = 'Never delivered.',"
            " made_at = %s WHERE approval_id = %s",
            (MAKER, clock(), held.approval.approval_id),
        )
    yield migrated
    store.close()


def test_migrating_twice_applies_each_migration_once(database):
    versions = [version for version, _ in pending_migrations()]

    assert migrate(database.admin_url, "approval-password-for-tests-only") == versions
    assert migrate(database.admin_url, "approval-password-for-tests-only") == []


def test_the_service_password_must_be_long(database):
    with pytest.raises(ValueError, match="at least 16"):
        migrate(database.admin_url, "short")


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM approvals.requests",
        "DELETE FROM approvals.staff",
        "UPDATE approvals.admin_changes SET detail = 'changed'",
        "DELETE FROM approvals.admin_changes",
        "DROP TABLE approvals.requests",
    ],
)
def test_the_service_role_can_remove_nothing(stored, statement):
    with stored.service() as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(statement)


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("DELETE FROM approvals.requests", "never removed"),
        ("TRUNCATE approvals.requests", "append-only"),
        ("UPDATE approvals.requests SET customer_id = 'CUS-000999'", "cannot change"),
        ("UPDATE approvals.requests SET request = '{}'", "cannot change"),
        (
            "UPDATE approvals.requests SET maker_comment = 'Edited later.'",
            "maker's step",
        ),
        ("TRUNCATE approvals.admin_changes", "append-only"),
    ],
)
def test_not_even_the_owner_can_rewrite_a_request(stored, statement, message):
    with (
        stored.admin() as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege, match=message),
    ):
        conn.execute(statement)


def test_a_settled_request_and_its_outcome_stay_as_they_are(stored, clock):
    with stored.service() as conn:
        conn.execute(
            "UPDATE approvals.requests SET status = 'approved', checker_id = %s,"
            " checker_decision = 'approve', checker_comment = 'Agreed.', checked_at = %s",
            (SEED_STAFF[1].staff_id, clock()),
        )
        conn.execute(
            "UPDATE approvals.requests SET outcome = 'executed', closed_at = %s,"
            " outcome_reason_codes = '{APPROVED_BY_HUMAN}'",
            (clock(),),
        )
        for statement, message in (
            ("UPDATE approvals.requests SET status = 'rejected'", "already settled"),
            ("UPDATE approvals.requests SET outcome = 'stopped'", "outcome"),
            (
                "UPDATE approvals.requests SET checker_comment = 'Edited.'",
                "checker's step",
            ),
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege, match=message):
                conn.execute(statement)


SAME_PERSON_CHECKS = (
    "UPDATE approvals.requests SET checker_id = maker_id, checker_decision = 'approve',"
    " checker_comment = 'Same person.', checked_at = made_at, status = 'approved'"
)


@pytest.mark.parametrize(
    "statement",
    [
        SAME_PERSON_CHECKS,
        "UPDATE approvals.requests SET outcome = 'executed', closed_at = now()",
        "UPDATE approvals.requests SET status = 'waiting'",
        "UPDATE approvals.requests SET checker_comment = 'Only part of a step.'",
    ],
)
def test_the_table_refuses_a_record_that_breaks_the_rules(stored, statement):
    with stored.service() as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(statement)


def test_a_store_that_cannot_reach_the_database_is_not_ready(stored):
    store = PostgresStore.connect(
        stored.service_url.replace("dbname=", "dbname=missing_"), timeout_seconds=0.5
    )
    try:
        assert not store.ready()
    finally:
        store.close()


def test_rows_read_back_are_the_contracts_that_were_stored(stored, clock):
    store = PostgresStore.connect(stored.service_url, wait=True)
    try:
        [held] = store.find_requests(RequestQuery())
        assert held.approval.maker_id == MAKER
        assert held.action.request.tool_name == "issue_refund"
        assert held.approval.created_at == clock()
    finally:
        store.close()
