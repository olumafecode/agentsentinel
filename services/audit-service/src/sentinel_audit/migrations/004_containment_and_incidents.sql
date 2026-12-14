-- Containment and incidents in the audit trail (US-06b, US-05, ADR-024).
-- An administrator's release of an agent, and the opening and closing of incidents,
-- become audit events beside the existing agent_quarantined. The check on
-- event_type is replaced by one that also accepts them.
--
-- The gateway reads an agent's latest agent_quarantined or agent_released event
-- before every action, and the dashboard lists an agent's open incidents. The
-- partial index holds only those four types, keyed by the agent each one names.

ALTER TABLE audit.events DROP CONSTRAINT events_event_type_check;
ALTER TABLE audit.events ADD CONSTRAINT events_event_type_check CHECK (event_type IN (
    'action_received', 'policy_evaluated', 'risk_assessed', 'decision_made',
    'approval_requested', 'approval_decided', 'action_executed', 'action_stopped',
    'agent_quarantined', 'explanation_generated', 'agent_released',
    'incident_opened', 'incident_closed'
));

CREATE INDEX events_by_agent_containment ON audit.events ((payload->>'agent_id'), position)
    WHERE event_type IN (
        'agent_quarantined', 'agent_released', 'incident_opened', 'incident_closed'
    );
