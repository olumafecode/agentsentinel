"""Commands of the explanation service (US-06a.2). From the repository root:

    py -m rag_service migrate          create or update the rag schema and the service's role
    py -m rag_service ingest           store the policy sections and their embeddings
    py -m rag_service setup            migrate, then ingest
    py -m rag_service download-model   fetch the embedding model into its cache folder

migrate needs RAG_ADMIN_DATABASE_URL (an account that may create schemas, roles and
the vector extension) and RAG_DB_PASSWORD, the service role's password. ingest
needs RAG_DATABASE_URL, which connects as that role. Both are safe to run again:
migrate applies only what is missing, and ingest changes nothing when the stored
sections are already the packaged ones.
"""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence

from rag_service import corpus
from rag_service.config import ConfigError, Settings
from rag_service.embeddings import HASH, get_embedder
from rag_service.index import ingest
from rag_service.migrate import migrate


def main(
    argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None
) -> int:
    parser = argparse.ArgumentParser(prog="python -m rag_service")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("migrate", "create or update the rag schema and the service's role"),
        ("ingest", "store the policy sections and their embeddings"),
        ("setup", "migrate, then ingest"),
        ("download-model", "fetch the embedding model into its cache folder"),
    ):
        commands.add_parser(name, help=text)
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    try:
        settings = Settings.from_env(env)
        if args.command in ("migrate", "setup"):
            _migrate(env)
        if args.command in ("ingest", "setup"):
            _ingest(settings)
        if args.command == "download-model":
            _download(settings)
    except (ConfigError, corpus.CorpusError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def _migrate(env: Mapping[str, str]) -> None:
    admin_url = env.get("RAG_ADMIN_DATABASE_URL", "")
    password = env.get("RAG_DB_PASSWORD", "")
    if not admin_url or not password:
        raise ConfigError("migrate needs RAG_ADMIN_DATABASE_URL and RAG_DB_PASSWORD")
    applied = migrate(admin_url, password)
    print(
        f"Applied {len(applied)} migration(s)"
        + (f": {', '.join(applied)}" if applied else "")
    )


def _ingest(settings: Settings) -> None:
    if settings.database_url is None:
        raise ConfigError("ingest needs RAG_DATABASE_URL")
    policies = corpus.load(settings.policy_dir)
    embedder = get_embedder(
        settings.embedding_model, settings.model_cache_dir, settings.embedding_threads
    )
    changed = ingest(settings.database_url, policies, embedder)
    state = "Stored" if changed else "Already stored:"
    print(
        f"{state} {len(policies.citable)} policy sections, corpus "
        f"{policies.sha256[:12]}, embedded with {embedder.name}."
    )


def _download(settings: Settings) -> None:
    if settings.embedding_model == HASH:
        print("The hash embedder needs no download.")
        return
    embedder = get_embedder(
        settings.embedding_model, settings.model_cache_dir, settings.embedding_threads
    )
    print(
        f"{embedder.name} is in {settings.model_cache_dir} ({embedder.dimension} dimensions)."
    )


if __name__ == "__main__":
    sys.exit(main())
