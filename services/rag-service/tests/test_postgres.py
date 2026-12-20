"""The policy sections in PostgreSQL with pgvector (US-06a.2, ADR-005).

Needs AUDIT_TEST_DATABASE_URL with pgvector available; skipped without it.
"""

import dataclasses

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from rag_service import __main__ as cli
from rag_service.corpus import Corpus, checksum
from rag_service.index import IndexNotReady, MemoryIndex, PgVectorIndex, ingest
from rag_service.migrate import SERVICE_ROLE, migrate, pending_migrations
from rag_service.retrieval import query_for

SERVICE_PASSWORD = "rag-password-for-tests-only"


def test_migrating_twice_applies_each_migration_once(database):
    assert migrate(database.admin_url, database.password) == ["001_policy_sections"]
    assert migrate(database.admin_url, database.password) == []
    assert [version for version, _ in pending_migrations()] == ["001_policy_sections"]


def test_a_hosted_databases_own_administrator_can_migrate_again(hosted_database):
    """Render's default user can create roles and enable pgvector but is not a
    superuser, and the setup runs again on every deployment (ADR-027)."""
    admin_url = hosted_database(roles=(SERVICE_ROLE,), extensions=("vector",))

    assert migrate(admin_url, SERVICE_PASSWORD) == ["001_policy_sections"]
    assert migrate(admin_url, SERVICE_PASSWORD) == []

    with psycopg.connect(admin_url) as conn:
        rights = conn.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolcanlogin"
            " FROM pg_roles WHERE rolname = %s",
            (SERVICE_ROLE,),
        ).fetchone()
    assert rights == (False, False, False, True)
    url = make_conninfo(admin_url, user=SERVICE_ROLE, password=SERVICE_PASSWORD)
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT current_user").fetchone()[0] == SERVICE_ROLE


def test_a_role_with_a_right_it_must_not_have_stops_the_migration(database):
    migrate(database.admin_url, database.password)
    granted = sql.SQL("ALTER ROLE {} CREATEDB").format(sql.Identifier(SERVICE_ROLE))
    removed = sql.SQL("ALTER ROLE {} NOCREATEDB").format(sql.Identifier(SERVICE_ROLE))
    with database.admin() as conn:
        conn.execute(granted)
    try:
        with pytest.raises(ValueError, match="rag_service has CREATEDB"):
            migrate(database.admin_url, database.password)
    finally:
        with database.admin() as conn:
            conn.execute(removed)


def test_a_short_password_is_refused(database):
    with pytest.raises(ValueError, match="at least 16 characters"):
        migrate(database.admin_url, "short")


def test_ingest_stores_every_citable_section_once(migrated, policies, embedder):
    assert ingest(migrated.service_url, policies, embedder) is True
    assert ingest(migrated.service_url, policies, embedder) is False

    with migrated.admin() as conn:
        corpus_row = conn.execute(
            "SELECT corpus_sha256, embedding_model, dimension FROM rag.corpus"
        ).fetchall()
        sections = conn.execute(
            "SELECT count(*), count(DISTINCT section_id) FROM rag.policy_sections"
        ).fetchone()
    assert corpus_row == [(policies.sha256, embedder.name, embedder.dimension)]
    assert sections == (len(policies.citable),) * 2


def test_a_changed_corpus_replaces_the_stored_one(migrated, policies, embedder):
    ingest(migrated.service_url, policies, embedder)
    section = dataclasses.replace(policies.sections[0], text="A changed rule.")
    changed = (section, *policies.sections[1:])
    edited = Corpus(sections=changed, sha256=checksum(changed))

    assert ingest(migrated.service_url, edited, embedder) is True

    with migrated.admin() as conn:
        stored = conn.execute("SELECT corpus_sha256 FROM rag.corpus").fetchall()
        body = conn.execute(
            "SELECT body FROM rag.policy_sections WHERE section_id = %s",
            (section.section_id,),
        ).fetchone()
    assert stored == [(edited.sha256,)]
    assert body == ("A changed rule.",)


def test_pgvector_ranks_the_sections_as_the_memory_index_does(
    migrated, policies, embedder, untrusted_refund
):
    ingest(migrated.service_url, policies, embedder)
    index = PgVectorIndex.connect(migrated.service_url, policies, embedder, wait=True)
    query = embedder.embed_query(query_for(untrusted_refund))
    try:
        stored = index.nearest(query, 10)
    finally:
        index.close()
    in_memory = MemoryIndex(policies, embedder).nearest(query, 10)

    assert [section for section, _ in stored] == [section for section, _ in in_memory]
    assert [round(score, 5) for _, score in stored] == [
        round(score, 5) for _, score in in_memory
    ]


def test_the_index_is_ready_only_for_the_packaged_corpus_and_model(
    migrated, policies, embedder
):
    class Renamed:
        """The same vectors under another model's name."""

        name = "another-model"
        dimension = embedder.dimension

    index = PgVectorIndex.connect(migrated.service_url, policies, embedder, wait=True)
    stale = PgVectorIndex.connect(migrated.service_url, policies, Renamed(), wait=True)
    try:
        assert not index.ready()
        ingest(migrated.service_url, policies, embedder)
        assert index.ready()
        assert not stale.ready()
    finally:
        index.close()
        stale.close()


def test_a_corpus_that_is_not_stored_finds_nothing(migrated, policies, embedder):
    ingest(migrated.service_url, policies, embedder)
    unknown = Corpus(sections=policies.sections, sha256="0" * 64)
    index = PgVectorIndex.connect(migrated.service_url, unknown, embedder, wait=True)
    try:
        with pytest.raises(IndexNotReady, match="no stored policy sections"):
            index.nearest(embedder.embed_query("refund"), 3)
    finally:
        index.close()


def test_the_service_role_can_read_and_replace_sections_and_nothing_else(migrated):
    with psycopg.connect(migrated.service_url, autocommit=True) as conn:
        conn.execute("SELECT count(*) FROM rag.policy_sections")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE rag.corpus SET dimension = 1")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE TABLE rag.extra (id int)")
    with migrated.admin() as conn:
        role = conn.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = %s",
            (SERVICE_ROLE,),
        ).fetchone()
    assert role == (False, False, False)


def test_setup_migrates_and_ingests_from_the_command_line(database, policies, capsys):
    env = {
        "RAG_ADMIN_DATABASE_URL": database.admin_url,
        "RAG_DB_PASSWORD": database.password,
        "RAG_DATABASE_URL": database.service_url,
        "RAG_EMBEDDING_MODEL": "hash",
    }

    assert cli.main(["setup"], env) == 0
    assert cli.main(["ingest"], env) == 0

    out = capsys.readouterr().out
    assert "Applied 1 migration(s): 001_policy_sections" in out
    assert f"Stored {len(policies.citable)} policy sections" in out
    assert f"Already stored: {len(policies.citable)} policy sections" in out
