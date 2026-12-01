-- Approval requests, staff, the lapse time and the log of administrators' changes
-- (US-03, ADR-020). Applied by `python -m approval_service migrate`, which creates the
-- schema, the schema_migrations table and the approval_service role before this file
-- runs. The column formats are those of StaffMember and ApprovalRequest in
-- data/synthetic/models.py.

-- Members of staff who sign in to decide, watch or administer held actions. Nobody is
-- ever deleted: an administrator disables an account instead.
CREATE TABLE approvals.staff (
    staff_id        text PRIMARY KEY CHECK (staff_id ~ '^USR[A-Z]{2,5}[0-9]{3}$'),
    display_name    text NOT NULL CHECK (length(display_name) BETWEEN 2 AND 80),
    roles           text[] NOT NULL CHECK (
        cardinality(roles) <= 4
        AND roles <@ ARRAY['approval_maker', 'approval_checker', 'analyst', 'administrator']
    ),
    active          boolean NOT NULL,
    password_hash   text NOT NULL CHECK (password_hash LIKE 'scrypt$%'),
    failed_sign_ins integer NOT NULL DEFAULT 0 CHECK (failed_sign_ins >= 0),
    locked_until    timestamptz,
    signed_out_at   timestamptz,
    created_at      timestamptz NOT NULL,
    last_sign_in_at timestamptz
);
COMMENT ON TABLE approvals.staff IS 'Staff accounts (StaffMember entity); passwords as salted scrypt hashes';

CREATE SEQUENCE approvals.approval_number AS integer MINVALUE 1 MAXVALUE 999999 NO CYCLE;

-- One row per held action. The held call, its reasons and its risk score are kept as
-- the gateway sent them; the steps staff take and the gateway's outcome are added later.
CREATE TABLE approvals.requests (
    approval_id          text PRIMARY KEY
        DEFAULT 'APR-' || lpad(nextval('approvals.approval_number')::text, 6, '0')
        CHECK (approval_id ~ '^APR-[0-9]{6}$'),
    correlation_id       text NOT NULL UNIQUE
        CHECK (correlation_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
    requested_by         text NOT NULL CHECK (requested_by ~ '^AGT-[0-9]{3}$'),
    customer_id          text NOT NULL CHECK (customer_id ~ '^CUS-[0-9]{6}$'),
    tool_name            text NOT NULL,
    kind                 text NOT NULL CHECK (kind IN ('refund', 'other')),
    reason               text NOT NULL CHECK (length(reason) BETWEEN 3 AND 300),
    status               text NOT NULL CHECK (status IN (
        'pending_review', 'pending_approval', 'approved', 'rejected', 'expired'
    )),
    maker_id             text REFERENCES approvals.staff,
    maker_decision       text CHECK (maker_decision IN ('proceed', 'decline')),
    maker_comment        text CHECK (length(maker_comment) BETWEEN 3 AND 500),
    made_at              timestamptz,
    checker_id           text REFERENCES approvals.staff,
    checker_decision     text CHECK (checker_decision IN ('approve', 'reject')),
    checker_comment      text CHECK (length(checker_comment) BETWEEN 3 AND 500),
    checked_at           timestamptz,
    created_at           timestamptz NOT NULL,
    expires_at           timestamptz NOT NULL,
    outcome              text CHECK (outcome IN ('executed', 'stopped')),
    outcome_reason_codes text[] NOT NULL DEFAULT '{}',
    closed_at            timestamptz,
    held_at              timestamptz NOT NULL,
    request              jsonb NOT NULL,
    reason_codes         text[] NOT NULL CHECK (cardinality(reason_codes) >= 1),
    risk                 jsonb,
    CHECK (expires_at > created_at),
    CHECK (num_nulls(maker_id, maker_decision, maker_comment, made_at) IN (0, 4)),
    CHECK (num_nulls(checker_id, checker_decision, checker_comment, checked_at) IN (0, 4)),
    CHECK (maker_id IS NULL OR kind = 'refund'),
    CHECK (maker_id IS DISTINCT FROM checker_id OR maker_id IS NULL),
    CHECK ((outcome IS NULL) = (closed_at IS NULL)),
    CHECK (outcome IS NULL OR status IN ('approved', 'rejected', 'expired')),
    CHECK (outcome IS DISTINCT FROM 'executed' OR status = 'approved')
);
COMMENT ON TABLE approvals.requests IS 'Held actions and the decisions on them (ApprovalRequest entity)';
CREATE INDEX requests_open_by_expiry ON approvals.requests (expires_at)
    WHERE status IN ('pending_review', 'pending_approval');
CREATE INDEX requests_unclosed ON approvals.requests (created_at, approval_id)
    WHERE outcome IS NULL AND status IN ('approved', 'rejected', 'expired');
CREATE INDEX requests_by_creation ON approvals.requests (created_at, approval_id);

-- A request is never deleted, the held call never changes, and a step, a settled
-- status or an outcome, once recorded, stays as it is. This holds for every role.
CREATE FUNCTION approvals.guard_request() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'UPDATE' THEN
        RAISE EXCEPTION 'approval requests are never removed: % on %.% is not allowed',
            TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.approval_id, NEW.correlation_id, NEW.requested_by, NEW.customer_id,
        NEW.tool_name, NEW.kind, NEW.reason, NEW.created_at, NEW.expires_at,
        NEW.held_at, NEW.request, NEW.reason_codes, NEW.risk)
       IS DISTINCT FROM
       (OLD.approval_id, OLD.correlation_id, OLD.requested_by, OLD.customer_id,
        OLD.tool_name, OLD.kind, OLD.reason, OLD.created_at, OLD.expires_at,
        OLD.held_at, OLD.request, OLD.reason_codes, OLD.risk) THEN
        RAISE EXCEPTION 'the held action of % cannot change', OLD.approval_id
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.made_at IS NOT NULL
       AND (NEW.maker_id, NEW.maker_decision, NEW.maker_comment, NEW.made_at)
           IS DISTINCT FROM (OLD.maker_id, OLD.maker_decision, OLD.maker_comment, OLD.made_at) THEN
        RAISE EXCEPTION 'the maker''s step on % cannot change', OLD.approval_id
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.checked_at IS NOT NULL
       AND (NEW.checker_id, NEW.checker_decision, NEW.checker_comment, NEW.checked_at)
           IS DISTINCT FROM (OLD.checker_id, OLD.checker_decision, OLD.checker_comment, OLD.checked_at) THEN
        RAISE EXCEPTION 'the checker''s step on % cannot change', OLD.approval_id
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.status NOT IN ('pending_review', 'pending_approval')
       AND NEW.status IS DISTINCT FROM OLD.status THEN
        RAISE EXCEPTION '% is already settled as %', OLD.approval_id, OLD.status
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.outcome IS NOT NULL
       AND (NEW.outcome, NEW.outcome_reason_codes, NEW.closed_at)
           IS DISTINCT FROM (OLD.outcome, OLD.outcome_reason_codes, OLD.closed_at) THEN
        RAISE EXCEPTION 'the outcome of % cannot change', OLD.approval_id
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER requests_guard BEFORE UPDATE OR DELETE ON approvals.requests
    FOR EACH ROW EXECUTE FUNCTION approvals.guard_request();

-- The lapse time an administrator set. Until one does, the service uses its configured
-- default (APPROVAL_LAPSE_MINUTES).
CREATE TABLE approvals.settings (
    only_row      boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    lapse_minutes integer NOT NULL CHECK (lapse_minutes BETWEEN 1 AND 1440),
    updated_by    text NOT NULL REFERENCES approvals.staff,
    updated_at    timestamptz NOT NULL
);
COMMENT ON TABLE approvals.settings IS 'The lapse time of held actions, as an administrator set it (RAP-4.4)';

-- Every change an administrator makes, kept for good.
CREATE TABLE approvals.admin_changes (
    change_number bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    changed_at    timestamptz NOT NULL,
    changed_by    text NOT NULL REFERENCES approvals.staff,
    action        text NOT NULL CHECK (action IN (
        'created_staff', 'changed_roles', 'disabled_staff', 'enabled_staff', 'set_lapse'
    )),
    subject       text NOT NULL CHECK (length(subject) BETWEEN 1 AND 40),
    detail        text NOT NULL CHECK (length(detail) BETWEEN 3 AND 300)
);
COMMENT ON TABLE approvals.admin_changes IS 'Administrators'' changes to staff and settings (AdminChange), append-only';

CREATE FUNCTION approvals.refuse_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'administrators'' changes are append-only: % on %.% is not allowed',
        TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END;
$$;

CREATE TRIGGER admin_changes_append_only BEFORE UPDATE OR DELETE ON approvals.admin_changes
    FOR EACH ROW EXECUTE FUNCTION approvals.refuse_change();
CREATE TRIGGER admin_changes_no_truncate BEFORE TRUNCATE ON approvals.admin_changes
    FOR EACH STATEMENT EXECUTE FUNCTION approvals.refuse_change();
CREATE TRIGGER requests_no_truncate BEFORE TRUNCATE ON approvals.requests
    FOR EACH STATEMENT EXECUTE FUNCTION approvals.refuse_change();

-- The service may add and read rows and record steps; it can delete nothing.
REVOKE ALL ON SCHEMA approvals FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA approvals FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA approvals FROM PUBLIC;
GRANT USAGE ON SCHEMA approvals TO approval_service;
GRANT SELECT, INSERT, UPDATE ON approvals.staff, approvals.requests, approvals.settings
    TO approval_service;
GRANT SELECT, INSERT ON approvals.admin_changes TO approval_service;
GRANT USAGE ON SEQUENCE approvals.approval_number TO approval_service;
