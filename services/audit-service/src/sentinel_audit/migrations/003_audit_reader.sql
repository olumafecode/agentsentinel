-- A role that can only read the audit trail (US-03, ADR-022). The dashboard signs in
-- with it to show administrators every event, and the explanation of a held action
-- to its approvers. The migrator creates the role before this file runs; it can log
-- in only once AUDIT_READER_DB_PASSWORD is set.

GRANT USAGE ON SCHEMA audit TO audit_reader;
GRANT SELECT ON audit.events TO audit_reader;
