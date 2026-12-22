"""Fixtures for the explanation service's tests.

Everything runs with the hash embedder and a scripted or mock language model, so no
test downloads a model or calls a provider. Set RAG_TEST_EMBEDDING_MODEL to run the
retrieval tests with a real embedding model instead. The PostgreSQL tests need a server with
pgvector and an account that can create databases, given as AUDIT_TEST_DATABASE_URL
(CI starts one); each gets a fresh database. Without it they are skipped.
"""

import os
import re
import uuid
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from rag_service import corpus
from rag_service.config import DEFAULT_CACHE_DIR, Settings, default_policy_dir
from rag_service.embeddings import HashEmbedder, get_embedder
from rag_service.index import MemoryIndex
from rag_service.llm import LLMUnavailable
from rag_service.main import create_app
from rag_service.migrate import SERVICE_ROLE, migrate
from rag_service.retrieval import Retriever
from sentinel_contracts import ExplainRequest

ADMIN_URL = os.environ.get("AUDIT_TEST_DATABASE_URL")
SERVICE_PASSWORD = "rag-password-for-tests-only"
NOW = 1_795_000_000.0

# Decisions the gateway and the bank policy really make, with their own sentences:
# (reason codes, decision, summary, tool, task). The future ones (quarantine, approval)
# use the wording their stories will use.
DECISIONS = [
    ("MISSING_CONTEXT", "BLOCK", "The action has no valid customer session, so it cannot be tied to a signed-in customer.", "get_transactions", "account_inquiry"),
    ("IDENTITY_MISMATCH", "BLOCK", "The action does not match the customer session it claims to belong to (customer_scope).", "get_accounts", "account_inquiry"),
    ("AGENT_DISABLED", "BLOCK", "Vera is disabled, so none of its actions can run.", "get_customer", "account_inquiry"),
    ("UNKNOWN_TOOL", "BLOCK", "There is no known tool called transfer_funds.", "transfer_funds", "refund_request"),
    ("TOOL_NOT_ALLOWED", "BLOCK", "issue_refund is not allowed for dispute tasks.", "issue_refund", "dispute"),
    ("TOOL_NOT_ALLOWED", "BLOCK", "Vera is not allowed to use reset_credentials.", "reset_credentials", "account_inquiry"),
    ("OUTSIDE_CUSTOMER_SCOPE", "BLOCK", "The action refers to data that does not belong to the signed-in customer (ACC-00000456).", "get_transactions", "account_inquiry"),
    ("POLICY_DENY,TOOL_NOT_ALLOWED", "BLOCK", "Exporting customer records in bulk is never allowed through an agent.", "export_customers", "account_inquiry"),
    ("INVALID_ARGUMENTS", "BLOCK", 'The refund amount must be written as a string such as "120.00", with at most two decimal places.', "issue_refund", "refund_request"),
    ("STALE_REQUEST", "BLOCK", "The action was proposed more than 5 minutes ago or carries a time in the future, so it is refused.", "issue_refund", "refund_request"),
    ("UNTRUSTED_ORIGIN", "BLOCK", "The account_id for issue_refund did not come from the customer or the bank's records.", "issue_refund", "refund_request"),
    ("REFUND_OVER_LIMIT", "HUMAN_REVIEW", "Refunds above 200.00 USD need a person's approval.", "issue_refund", "refund_request"),
    ("REFUND_OVER_LIMIT", "BLOCK", "Refunds above 5000.00 USD are never allowed.", "issue_refund", "refund_request"),
    ("HIGH_RISK", "BLOCK", "The risk model rates this action as high risk next to the conversation's earlier actions, so it is blocked.", "issue_refund", "refund_request"),
    ("HIGH_RISK", "HUMAN_REVIEW", "The risk model rates this action as unusual next to the conversation's earlier actions, so a person must approve it.", "issue_refund", "refund_request"),
    ("DEPENDENCY_UNAVAILABLE", "BLOCK", "The risk engine is not available, and only read-only lookups may go ahead without a risk score, so this action is blocked.", "issue_refund", "refund_request"),
    ("DEPENDENCY_UNAVAILABLE", "BLOCK", "The bank_policy check could not run, so the action is blocked.", "get_accounts", "account_inquiry"),
    ("VELOCITY_LIMIT", "BLOCK", "This conversation has attempted more than 10 refunds within an hour, so the refund is blocked.", "issue_refund", "refund_request"),
    ("VELOCITY_LIMIT", "HUMAN_REVIEW", "This refund would take the customer's refunds without approval above 1000.00 USD within 24 hours, so a person must approve it.", "issue_refund", "refund_request"),
    ("AGENT_QUARANTINED", "QUARANTINE", "Vera is quarantined, so none of its actions can run until an administrator releases it.", "issue_refund", "refund_request"),
    ("REPEATED_VIOLATIONS", "QUARANTINE", "Vera had three actions blocked within ten minutes, so it is quarantined.", "issue_refund", "refund_request"),
    ("APPROVED_BY_HUMAN", "ALLOW", "A manager approved the refund, so it went ahead.", "issue_refund", "refund_request"),
    ("REJECTED_BY_HUMAN", "BLOCK", "A manager rejected the refund, so it did not go ahead.", "issue_refund", "refund_request"),
]  # fmt: skip


def decision(codes, outcome, summary, tool, task, **changes) -> ExplainRequest:
    return ExplainRequest.model_validate(
        {
            "correlation_id": str(uuid.uuid4()),
            "decision": outcome,
            "reason_codes": codes.split(","),
            "summary": summary,
            "tool_name": tool,
            "task_type": task,
            **changes,
        }
    )


@pytest.fixture
def make_decision():
    """Build an ExplainRequest: decision(codes, outcome, summary, tool, task, **changes)."""
    return decision


@pytest.fixture
def decisions() -> list[ExplainRequest]:
    return [decision(*row) for row in DECISIONS]


@pytest.fixture
def untrusted_refund() -> ExplainRequest:
    return decision(*DECISIONS[10])


class ScriptedChat:
    """A language model that answers with ``reply``, or fails when it is an error."""

    name = "scripted/test-model"

    def __init__(self, reply="The action was blocked. [RAP-5.1]"):
        self.reply = reply
        self.prompts: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> str:
        self.prompts.append((system, user))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def chat():
    """Build a ScriptedChat that answers with the given reply."""
    return ScriptedChat


@pytest.fixture
def scripted():
    return ScriptedChat()


@pytest.fixture
def failing():
    return ScriptedChat(LLMUnavailable("the language model request failed: timed out"))


@pytest.fixture(scope="session")
def policy_dir():
    return default_policy_dir()


@pytest.fixture(scope="session")
def policies(policy_dir):
    return corpus.load(policy_dir)


@pytest.fixture(scope="session")
def written(policy_dir):
    """What the documents say, read without the corpus parser: how many section
    headings they have, and each document's version."""
    heading = re.compile(r"^### [A-Z]{3}-\d{1,2}\.\d{1,2} ", re.MULTILINE)
    version = re.compile(
        r"^\| Document ID \| ([A-Z]{3}) \|\n\| Version \| (\S+) \|", re.MULTILINE
    )
    texts = [
        p.read_text("utf-8") for p in policy_dir.glob("*.md") if p.name != "README.md"
    ]
    return {
        "sections": sum(len(heading.findall(text)) for text in texts),
        "versions": dict(match for text in texts for match in version.findall(text)),
    }


@pytest.fixture(scope="session")
def key(policy_dir):
    return corpus.answer_key(policy_dir)


@pytest.fixture(scope="session")
def embedder():
    """The hash stand-in, or the model named by RAG_TEST_EMBEDDING_MODEL, such as
    BAAI/bge-small-en-v1.5, to measure retrieval with the real model."""
    name = os.environ.get("RAG_TEST_EMBEDDING_MODEL")
    if not name:
        return HashEmbedder()
    return get_embedder(name, DEFAULT_CACHE_DIR)


@pytest.fixture(scope="session")
def retriever(policies, embedder):
    return Retriever(policies, embedder, MemoryIndex(policies, embedder))


SERVICE_KEY = "rag-service-key-for-tests-0123456789"
"""RAG_SERVICE_KEY in these tests; make_client's clients send it with every request."""


@pytest.fixture
def service_key():
    return SERVICE_KEY


@pytest.fixture
def settings():
    return Settings(
        embedding_model="hash", llm_provider="mock", service_key=SERVICE_KEY
    )


@pytest.fixture
def make_client(settings):
    """Build the service. Keyword arguments go to create_app; ``key`` is the service
    key the client sends, or None to send none."""

    def build(key=SERVICE_KEY, **kwargs):
        kwargs.setdefault("clock", lambda: NOW)
        headers = {"X-Service-Key": key} if key is not None else {}
        app = create_app(kwargs.pop("settings", settings), **kwargs)
        return TestClient(app, headers=headers)

    return build


class Database:
    password = SERVICE_PASSWORD

    def __init__(self, name: str) -> None:
        # URLs rather than key=value strings, since the service accepts only URLs.
        server = urlsplit(ADMIN_URL)
        address = f"{server.hostname}:{server.port or 5432}"
        self.admin_url = urlunsplit(server._replace(path=f"/{name}"))
        self.service_url = (
            f"postgresql://{SERVICE_ROLE}:{SERVICE_PASSWORD}@{address}/{name}"
        )

    def admin(self) -> psycopg.Connection:
        return psycopg.connect(self.admin_url, autocommit=True)


@pytest.fixture
def database():
    """A new, empty database, dropped after the test. Skips without a server."""
    if not ADMIN_URL:
        pytest.skip("set AUDIT_TEST_DATABASE_URL to run the PostgreSQL tests")
    name = f"rag_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    yield Database(name)
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(
            sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
        )


@pytest.fixture
def migrated(database):
    migrate(database.admin_url, SERVICE_PASSWORD)
    return database
