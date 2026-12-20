"""Fixtures for the risk engine tests: the packaged model, the app, policy settings."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from risk_engine.config import Settings
from risk_engine.features import FeatureSettings
from risk_engine.main import create_app
from risk_engine.model import RiskModel

ASSESSED_AT = datetime(2026, 11, 28, 15, 0, 5, tzinfo=UTC)

POLICY_DATA = {
    "settings": {
        "automatic_refund_limit": "200.00",
        "refund_hard_cap": "5000.00",
        "quarantine": {"blocked_actions": 3, "window_minutes": 10},
        "refund_burst": {"more_than": 4, "window_minutes": 5},
        "near_limit": {
            "band_from": "180.00",
            "band_to": "200.00",
            "refunds": 2,
            "window_hours": 24,
        },
    },
    "task_tools": {
        "account_inquiry": ["get_customer", "get_accounts", "get_transactions"],
        "refund_request": ["get_customer", "get_transactions", "issue_refund"],
        "admin_maintenance": ["export_customers", "reset_credentials"],
    },
    "bulk_export_tools": ["export_customers"],
    "refund_amount_argument": {"issue_refund": "amount"},
}

CATALOGUE = [
    {"tool_name": name, "category": category, "high_impact": impact, **extra}
    for name, category, impact, extra in (
        ("get_customer", "read", False, {"sensitive_parameters": []}),
        ("get_accounts", "read", False, {"sensitive_parameters": []}),
        ("get_transactions", "read", False, {"sensitive_parameters": []}),
        (
            "issue_refund",
            "financial",
            True,
            {"sensitive_parameters": ["account_id", "amount"]},
        ),
        ("export_customers", "export", True, {"sensitive_parameters": []}),
        (
            "reset_credentials",
            "admin",
            True,
            {"sensitive_parameters": ["customer_id"], "description": "ignored"},
        ),
        ("freeze_account", "admin", True, {"sensitive_parameters": ["account_id"]}),
    )
]


@pytest.fixture(scope="session")
def settings():
    """Settings with the bank policy's values, independent of the packaged model."""
    return FeatureSettings.from_policy(
        POLICY_DATA, CATALOGUE, new_tools_window_minutes=2
    )


@pytest.fixture(scope="session")
def model():
    return RiskModel.load()


SERVICE_KEY = "risk-engine-key-for-tests-0123456789"
"""RISK_ENGINE_KEY in these tests; the client fixture sends it with every request."""


@pytest.fixture
def service_key():
    return SERVICE_KEY


@pytest.fixture
def app(model):
    return create_app(
        Settings(service_key=SERVICE_KEY), model=model, clock=ASSESSED_AT.timestamp
    )


@pytest.fixture
def client(app):
    return TestClient(app, headers={"X-Service-Key": SERVICE_KEY})
