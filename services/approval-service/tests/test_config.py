"""Settings come from environment variables and are checked at start-up."""

import pytest

from approval_service.config import ConfigError, Settings

KEYS = {
    "APPROVAL_SERVICE_KEY": "s" * 32,
    "STAFF_TOKEN_KEY": "t" * 32,
}


def test_only_the_two_keys_are_required_and_the_lapse_defaults_to_a_day():
    settings = Settings.from_env(KEYS)

    assert settings.database_url is None
    assert settings.lapse_minutes == 24 * 60
    assert settings.staff_passwords == {}


def test_every_setting_is_read():
    settings = Settings.from_env(
        KEYS
        | {
            "APPROVAL_DATABASE_URL": "postgresql://approval_service:pw@db/agentsentinel",
            "APPROVAL_LAPSE_MINUTES": "60",
            "STAFF_PASSWORD_USRRAPP001": "maker-password-01",
            "STAFF_PASSWORD_USRASA001": "admin-password-01",
            "STAFF_PASSWORD_USRRAV001": "",
            "STAFF_PASSWORD_nobody": "ignored-password",
        }
    )

    assert settings.database_url.startswith("postgresql://")
    assert settings.lapse_minutes == 60
    assert settings.staff_passwords == {
        "USRRAPP001": "maker-password-01",
        "USRASA001": "admin-password-01",
    }


def test_secrets_never_appear_in_the_settings_text():
    settings = Settings.from_env(
        KEYS
        | {
            "APPROVAL_DATABASE_URL": "postgresql://u:secret-db-password@db/x",
            "STAFF_PASSWORD_USRRAPP001": "maker-password-01",
        }
    )

    text = repr(settings)
    assert "s" * 32 not in text
    assert "t" * 32 not in text
    assert "secret-db-password" not in text
    assert "maker-password-01" not in text


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"APPROVAL_SERVICE_KEY": ""}, "APPROVAL_SERVICE_KEY must be at least 32"),
        ({"STAFF_TOKEN_KEY": "short"}, "STAFF_TOKEN_KEY must be at least 32"),
        ({"STAFF_TOKEN_KEY": "s" * 32}, "must differ"),
        ({"APPROVAL_DATABASE_URL": "mysql://db"}, "must start with postgresql://"),
        ({"APPROVAL_LAPSE_MINUTES": "0"}, "between 1 and 1440"),
        ({"APPROVAL_LAPSE_MINUTES": "1441"}, "between 1 and 1440"),
        ({"APPROVAL_LAPSE_MINUTES": "an hour"}, "whole number"),
    ],
)
def test_a_wrong_setting_stops_the_service(changes, message):
    with pytest.raises(ConfigError, match=message):
        Settings.from_env(KEYS | changes)
