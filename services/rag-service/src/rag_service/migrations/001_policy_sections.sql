-- The policy sections the explanation service retrieves, with their embeddings
-- (US-06a.2, ADR-005, ADR-019). Applied by `python -m rag_service migrate`, which
-- creates the schema, the vector extension, the schema_migrations table and the
-- rag_service role before this file runs.

-- The corpus the sections came from: one row, replaced whenever the documents or
-- the embedding model change.
CREATE TABLE rag.corpus (
    corpus_sha256   text PRIMARY KEY CHECK (corpus_sha256 ~ '^[0-9a-f]{64}$'),
    embedding_model text NOT NULL CHECK (length(embedding_model) BETWEEN 1 AND 120),
    dimension       integer NOT NULL CHECK (dimension BETWEEN 1 AND 4096),
    loaded_at       timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE rag.corpus IS 'The policy documents and embedding model the sections were built from';

CREATE TABLE rag.policy_sections (
    corpus_sha256  text NOT NULL REFERENCES rag.corpus ON DELETE CASCADE,
    section_id     text NOT NULL CHECK (section_id ~ '^[A-Z]{3}-[0-9]{1,2}\.[0-9]{1,2}$'),
    document_id    text NOT NULL CHECK (document_id ~ '^[A-Z]{3}$'),
    document_title text NOT NULL,
    version        text NOT NULL,
    part           text NOT NULL,
    title          text NOT NULL,
    body           text NOT NULL,
    embedding      vector NOT NULL,
    PRIMARY KEY (corpus_sha256, section_id)
);
COMMENT ON TABLE rag.policy_sections IS 'One row per citable section of data/policy-documents';

-- The service reads the sections and replaces them on ingest; nothing else.
REVOKE ALL ON SCHEMA rag FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA rag FROM PUBLIC;
GRANT USAGE ON SCHEMA rag TO rag_service;
GRANT SELECT, INSERT, DELETE ON rag.corpus, rag.policy_sections TO rag_service;
