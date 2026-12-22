-- The gateway's record of decisions by correlation ID (US-23b.1, ADR-028).
-- Every gateway replica that uses this database shares it, so a correlation ID is
-- decided once, and an action run once, however many replicas a request reaches
-- (NFR-03). It replaces the record each gateway kept in its own memory (ADR-012).
--
-- It is not part of the audit trail. It lives in its own schema, because the gateway
-- changes and deletes its rows: it claims a correlation ID, stores the outcome once
-- it is decided, gives up a claim whose decision failed, and removes rows after an
-- hour. The audit schema stays append-only.

CREATE SCHEMA gateway;

CREATE TABLE gateway.decisions (
    correlation_id text PRIMARY KEY
        CHECK (correlation_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
    fingerprint    text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    claim          uuid NOT NULL,
    created_at     timestamptz NOT NULL,
    outcome        jsonb,
    decided_at     timestamptz,
    CHECK ((outcome IS NULL) = (decided_at IS NULL))
);
COMMENT ON TABLE gateway.decisions IS 'The outcome of each correlation ID, kept for an hour (ADR-028)';
CREATE INDEX decisions_by_age ON gateway.decisions (created_at);

-- Only the gateway uses it. The dashboard's audit_reader gets nothing here.
REVOKE ALL ON SCHEMA gateway FROM PUBLIC;
GRANT USAGE ON SCHEMA gateway TO sentinel_gateway;
GRANT SELECT, INSERT, UPDATE, DELETE ON gateway.decisions TO sentinel_gateway;
