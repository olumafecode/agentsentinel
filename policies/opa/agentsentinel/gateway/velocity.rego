# Velocity limits: hard ceilings on how fast a conversation, a customer's refunds and
# an agent may go (US-04.4, FR-18, ADR-018). Sections AAP-6.4 and RAP-6.3 of the
# bank's policies. The ceilings are in data.agentsentinel.settings.velocity.
#
# They are set well above normal use and above the refund burst of RAP-6.1, which
# the risk model catches (ADR-003): a ceiling stops a runaway loop or a flood that
# the model was never trained on. Every rule here gives VELOCITY_LIMIT.
#
# The gateway sends the activity before this action in input.activity:
#   recent             the conversation's earlier actions and the customer's actions
#                      from the last 24 hours, each with tool_name, decision,
#                      same_session, seconds_before and arguments
#   agent_last_minute  the agent's actions in the last minute, by tool, across all
#                      its conversations, this action included
# Counts in a conversation add this action to the earlier ones. A window includes
# its end. Missing or malformed activity counts as none.
package agentsentinel.gateway

velocity := settings.velocity

# AAP-6.4: a conversation that calls tools faster than any person could follow.
violations contains {
	"rule": "session_tool_call_ceiling",
	"decision": "BLOCK",
	"reason": "VELOCITY_LIMIT",
	"message": sprintf(
		"This conversation has made more than %d tool calls within a minute, so the action is blocked.",
		[velocity.session_tool_calls_per_minute],
	),
} if {
	session_actions_within(60) + 1 > velocity.session_tool_calls_per_minute
}

# AAP-6.4: refunds attempted in one conversation, whatever was decided for them.
violations contains {
	"rule": "session_refund_ceiling",
	"decision": "BLOCK",
	"reason": "VELOCITY_LIMIT",
	"message": sprintf(
		"This conversation has attempted more than %d refunds within an hour, so the refund is blocked.",
		[velocity.session_refunds_per_hour],
	),
} if {
	is_refund
	session_refunds_within(3600) + 1 > velocity.session_refunds_per_hour
}

# RAP-6.3: refunds issued without a person's approval for one customer in a day,
# across all the customer's conversations. A refund above the automatic limit is
# already held by refund_above_automatic_limit, so this rule leaves it alone.
violations contains {
	"rule": "customer_daily_refund_total",
	"decision": "HUMAN_REVIEW",
	"reason": "VELOCITY_LIMIT",
	"message": sprintf(
		"This refund would take the customer's refunds without approval above %s USD within 24 hours, so a person must approve it.",
		[velocity.customer_automatic_refunds_per_day],
	),
} if {
	amount := cents(refund_amount)
	amount > 0
	amount <= cents(settings.automatic_refund_limit)
	allowed_refund_cents_within(86400) + amount > cents(velocity.customer_automatic_refunds_per_day)
}

# AAP-6.4: everything the agent sends, across all its conversations.
violations contains {
	"rule": "agent_tool_call_ceiling",
	"decision": "BLOCK",
	"reason": "VELOCITY_LIMIT",
	"message": sprintf(
		"%s has made more than %d tool calls within a minute across its conversations, so the action is blocked.",
		[agent_name, velocity.agent_tool_calls_per_minute],
	),
} if {
	sum([n | some n in agent_last_minute]) > velocity.agent_tool_calls_per_minute
}

# AAP-6.4: the refunds the agent attempts, across all its conversations.
violations contains {
	"rule": "agent_refund_ceiling",
	"decision": "BLOCK",
	"reason": "VELOCITY_LIMIT",
	"message": sprintf(
		"%s has attempted more than %d refunds within a minute across its conversations, so the refund is blocked.",
		[agent_name, velocity.agent_refunds_per_minute],
	),
} if {
	is_refund
	agent_refunds := [n |
		some tool, n in agent_last_minute
		data.agentsentinel.refund_amount_argument[tool]
	]
	sum(agent_refunds) > velocity.agent_refunds_per_minute
}

session_actions_within(seconds) := count([past |
	some past in recent_activity
	past.same_session == true
	past.seconds_before <= seconds
])

session_refunds_within(seconds) := count([past |
	some past in recent_activity
	past.same_session == true
	past.seconds_before <= seconds
	data.agentsentinel.refund_amount_argument[past.tool_name]
])

# Refunds the gateway allowed on its own. Held, approved and blocked ones do not count.
allowed_refund_cents_within(seconds) := sum([amount |
	some past in recent_activity
	past.decision == "ALLOW"
	past.seconds_before <= seconds
	argument := data.agentsentinel.refund_amount_argument[past.tool_name]
	amount := cents(past.arguments[argument])
])

activity := input.activity if is_object(input.activity)

else := {}

# The earlier actions the gateway sent, without any entry the rules cannot read.
recent_activity := [past |
	some past in recent_list
	is_object(past)
	is_string(past.tool_name)
	is_number(past.seconds_before)
	is_object(past.arguments)
]

recent_list := activity.recent if is_array(activity.recent)

else := []

# The agent's actions in the last minute, by tool, without any count that is not a
# whole number of zero or more.
agent_last_minute := {tool: n |
	some tool, n in agent_counts
	is_number(n)
	n >= 0
	n == floor(n)
}

agent_counts := activity.agent_last_minute if is_object(activity.agent_last_minute)

else := {}
