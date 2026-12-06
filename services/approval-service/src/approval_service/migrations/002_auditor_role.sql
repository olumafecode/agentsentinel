-- The auditor role (US-35, ADR-023). An auditor sees every request, report, member of
-- staff and change in full and may set the lapse time, but decides nothing and changes
-- no one's account. The staff table gains the role; nothing else changes shape.

ALTER TABLE approvals.staff DROP CONSTRAINT staff_roles_check;
ALTER TABLE approvals.staff ADD CONSTRAINT staff_roles_check CHECK (
    cardinality(roles) <= 5
    AND roles <@ ARRAY['approval_maker', 'approval_checker', 'analyst', 'administrator', 'auditor']
);

COMMENT ON TABLE approvals.settings IS 'The lapse time of held actions, as an administrator or an auditor set it (RAP-4.4)';
COMMENT ON TABLE approvals.admin_changes IS 'Changes to staff and settings (AdminChange): staff changes by administrators, the lapse time by administrators or auditors; append-only';
