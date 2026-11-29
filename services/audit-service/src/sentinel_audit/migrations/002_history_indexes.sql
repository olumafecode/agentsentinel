-- Indexes for the gateway's history reads (US-04.4, ADR-018).
-- The gateway reads a session's and a customer's recent tool calls for the risk
-- engine and the velocity limits, and counts an agent's actions in the last minute.
-- Without these, each read would scan the whole trail.

CREATE INDEX tool_calls_by_session ON audit.tool_calls (session_id, requested_at);
CREATE INDEX tool_calls_by_customer ON audit.tool_calls (customer_scope, requested_at);
CREATE INDEX events_by_type_and_time ON audit.events (event_type, created_at);
