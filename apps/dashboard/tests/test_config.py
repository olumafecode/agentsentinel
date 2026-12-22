"""The dashboard's settings."""

import re
from pathlib import Path

import pytest

from dashboard.config import ConfigError, Settings, default_policy_dir

KEY = "k" * 32


def test_the_defaults_suit_a_local_run():
    settings = Settings.from_env({"DASHBOARD_SESSION_KEY": KEY})
    assert settings.approval_service_url == "http://localhost:8004"
    assert settings.audit_database_url is None
    assert settings.secure_cookies is True
    assert settings.timeout_seconds == 5.0
    assert settings.policy_dir == default_policy_dir()
    assert (settings.policy_dir / "README.md").is_file()
    assert settings.service_urls == {}


def test_every_setting_is_read(tmp_path):
    settings = Settings.from_env(
        {
            "DASHBOARD_SESSION_KEY": KEY,
            "APPROVAL_SERVICE_URL": "http://approval-service:8004",
            "AUDIT_READER_DATABASE_URL": "postgresql://audit_reader:pw@postgres/agentsentinel",
            "DASHBOARD_SECURE_COOKIES": "FALSE",
            "DASHBOARD_TIMEOUT_SECONDS": "2.5",
            "POLICY_DIR": str(tmp_path),
            "GATEWAY_URL": "http://gateway:8000",
            "OPA_URL": "http://opa:8181",
            "RISK_ENGINE_URL": "http://risk-engine:8002",
            "RAG_SERVICE_URL": "http://rag-service:8003",
            "BANK_URL": "https://bank.example",
            "SOMETHING_URL": "http://ignored",
        }
    )
    assert settings.approval_service_url == "http://approval-service:8004"
    assert settings.audit_database_url.startswith("postgresql://audit_reader")
    assert settings.secure_cookies is False
    assert settings.timeout_seconds == 2.5
    assert settings.policy_dir == tmp_path
    assert settings.service_urls == {
        "GATEWAY_URL": "http://gateway:8000",
        "OPA_URL": "http://opa:8181",
        "RISK_ENGINE_URL": "http://risk-engine:8002",
        "RAG_SERVICE_URL": "http://rag-service:8003",
        "BANK_URL": "https://bank.example",
    }


def test_secrets_stay_out_of_the_representation():
    settings = Settings(
        session_key=KEY, audit_database_url="postgresql://audit_reader:secret@db/x"
    )
    assert KEY not in repr(settings)
    assert "secret" not in repr(settings)


@pytest.mark.parametrize(
    ("environ", "message"),
    [
        ({}, "DASHBOARD_SESSION_KEY must be at least 32"),
        (
            {"DASHBOARD_SESSION_KEY": "short"},
            "DASHBOARD_SESSION_KEY must be at least 32",
        ),
        (
            {"DASHBOARD_SESSION_KEY": KEY, "APPROVAL_SERVICE_URL": "approval:8004"},
            "APPROVAL_SERVICE_URL must start with",
        ),
        (
            {"DASHBOARD_SESSION_KEY": KEY, "AUDIT_READER_DATABASE_URL": "mysql://x"},
            "AUDIT_READER_DATABASE_URL must start with",
        ),
        (
            {"DASHBOARD_SESSION_KEY": KEY, "DASHBOARD_SECURE_COOKIES": "yes"},
            "DASHBOARD_SECURE_COOKIES must be true or false",
        ),
        (
            {"DASHBOARD_SESSION_KEY": KEY, "DASHBOARD_TIMEOUT_SECONDS": "soon"},
            "DASHBOARD_TIMEOUT_SECONDS must be a number",
        ),
        (
            {"DASHBOARD_SESSION_KEY": KEY, "DASHBOARD_TIMEOUT_SECONDS": "0"},
            "DASHBOARD_TIMEOUT_SECONDS must be between",
        ),
        (
            {"DASHBOARD_SESSION_KEY": KEY, "DASHBOARD_TIMEOUT_SECONDS": "31"},
            "DASHBOARD_TIMEOUT_SECONDS must be between",
        ),
        (
            {"DASHBOARD_SESSION_KEY": KEY, "GATEWAY_URL": "gateway:8000"},
            "GATEWAY_URL must start with",
        ),
    ],
)
def test_a_bad_setting_is_refused(environ, message):
    with pytest.raises(ConfigError, match=message):
        Settings.from_env(environ)


def test_the_build_is_the_commit_the_image_was_built_from():
    commit = "34277a3" + "0" * 33

    assert Settings.from_env({"DASHBOARD_SESSION_KEY": KEY}).build_sha is None
    built = Settings.from_env({"DASHBOARD_SESSION_KEY": KEY, "BUILD_SHA": commit})
    assert built.build_sha == commit
    local = Settings.from_env({"DASHBOARD_SESSION_KEY": KEY, "BUILD_SHA": " "})
    assert local.build_sha is None
    with pytest.raises(ConfigError, match="BUILD_SHA must be a commit SHA"):
        Settings.from_env({"DASHBOARD_SESSION_KEY": KEY, "BUILD_SHA": "<b>main</b>"})


def test_only_the_services_on_the_health_panel_can_be_set():
    with pytest.raises(ConfigError, match="SOMETHING_URL is not a service"):
        Settings(session_key=KEY, service_urls={"SOMETHING_URL": "http://x"})


def test_a_missing_policy_folder_is_refused(tmp_path):
    missing = tmp_path / "missing"
    expected = re.escape(f"POLICY_DIR {missing} is not a folder")
    with pytest.raises(ConfigError, match=expected):
        Settings.from_env({"DASHBOARD_SESSION_KEY": KEY, "POLICY_DIR": str(missing)})


def test_the_default_policy_folder_is_the_repositorys():
    assert default_policy_dir() == (
        Path(__file__).resolve().parents[3] / "data" / "policy-documents"
    )
