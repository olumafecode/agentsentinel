"""python -m approval_service migrate, seed and setup."""

from approval_service.__main__ import main
from approval_service.postgres import PostgresStore
from approval_service.staff import SEED_STAFF

SERVICE_PASSWORD = "approval-password-for-tests-only"
PASSWORDS = {
    f"STAFF_PASSWORD_{person.staff_id}": f"{person.staff_id.lower()}-first-pw"
    for person in SEED_STAFF
}


def env_for(database, **extra):
    return {
        "APPROVAL_ADMIN_DATABASE_URL": database.admin_url,
        "APPROVAL_DB_PASSWORD": SERVICE_PASSWORD,
        "APPROVAL_DATABASE_URL": database.service_url,
        **PASSWORDS,
        **extra,
    }


def test_setup_creates_the_schema_and_the_five_staff_and_is_safe_to_repeat(
    database, capsys
):
    env = env_for(database)

    assert main(["setup"], env) == 0
    first = capsys.readouterr().out
    assert main(["setup"], env) == 0
    second = capsys.readouterr().out

    assert "Applied 2 migration(s): 001_approvals, 002_auditor_role" in first
    assert (
        "Created 5 member(s) of staff: USRRAPP001, USRRAPP002, USRRAV001, USRASA001,"
        " USRAUDIT001" in first
    )
    assert "Applied 0 migration(s)" in second
    assert "Created 0 member(s) of staff. Already there: USRRAPP001" in second
    store = PostgresStore.connect(database.service_url, wait=True)
    try:
        assert store.ready()
        assert [m.display_name for m in store.list_staff()] == [
            "Casey Brooks",
            "Skyler Grant",
            "Morgan Hale",
            "Jordan Price",
            "Riley Chen",
        ]
    finally:
        store.close()


def test_seeding_again_keeps_what_an_administrator_changed(migrated, capsys):
    env = env_for(migrated)
    assert main(["seed"], env) == 0
    with migrated.admin() as conn:
        conn.execute(
            "UPDATE approvals.staff SET roles = '{analyst}' WHERE staff_id = 'USRRAPP001'"
        )

    assert (
        main(["seed"], env | {"STAFF_PASSWORD_USRRAPP001": "a-different-password"}) == 0
    )

    with migrated.admin() as conn:
        roles = conn.execute(
            "SELECT roles FROM approvals.staff WHERE staff_id = 'USRRAPP001'"
        ).fetchone()[0]
    assert roles == ["analyst"]


def test_each_command_says_which_setting_is_missing(database, capsys):
    env = env_for(database)

    assert main(["migrate"], {}) == 2
    assert (
        "APPROVAL_ADMIN_DATABASE_URL and APPROVAL_DB_PASSWORD"
        in capsys.readouterr().err
    )
    assert (
        main(["seed"], {k: v for k, v in env.items() if k != "APPROVAL_DATABASE_URL"})
        == 2
    )
    assert "seed needs APPROVAL_DATABASE_URL" in capsys.readouterr().err
    assert main(["migrate"], env) == 0
    missing = {k: v for k, v in env.items() if k != "STAFF_PASSWORD_USRASA001"}
    assert main(["seed"], missing) == 2
    assert "set STAFF_PASSWORD_USRASA001" in capsys.readouterr().err


def test_a_first_password_must_be_long_enough(migrated, capsys):
    env = env_for(migrated, STAFF_PASSWORD_USRRAV001="short")

    assert main(["seed"], env) == 2
    assert (
        "STAFF_PASSWORD_USRRAV001 must be between 12 and 200" in capsys.readouterr().err
    )
