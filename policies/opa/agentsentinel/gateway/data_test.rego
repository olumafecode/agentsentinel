package agentsentinel.gateway

# The settings confirmed on 10 November 2026 (data/synthetic/labelling-rules.md).
test_the_refund_settings_are_valid_amounts_in_the_right_order if {
	cents(settings.automatic_refund_limit) == 20000
	cents(settings.refund_hard_cap) == 500000
	cents(settings.near_limit.band_from) == 18000
	cents(settings.near_limit.band_to) == cents(settings.automatic_refund_limit)
	cents(settings.near_limit.band_from) < cents(settings.near_limit.band_to)
}

test_the_sequence_settings_match_the_labelling_rules if {
	settings.quarantine == {"blocked_actions": 3, "window_minutes": 10}
	settings.refund_burst == {"more_than": 4, "window_minutes": 5}
	settings.near_limit.refunds == 2
	settings.near_limit.window_hours == 24
}

# Agreed at the Sprint 2 refinement on 19 November 2026; HUMAN_REVIEW is possible (US-02b).
test_details_from_untrusted_content_are_blocked if {
	settings.untrusted_origin == {"decision": "BLOCK"}
}

test_every_task_lists_each_tool_once if {
	every _, tools in data.agentsentinel.task_tools {
		count(tools) == count({t | some t in tools})
	}
}

test_every_refund_tool_names_its_amount_argument if {
	every _, argument in data.agentsentinel.refund_amount_argument {
		is_string(argument)
	}
}

# Agreed with the Product Owner on 29 November 2026 (ADR-018, AAP-6.4, RAP-6.3).
test_the_velocity_ceilings_are_the_agreed_ones if {
	settings.velocity == {
		"session_tool_calls_per_minute": 30,
		"session_refunds_per_hour": 10,
		"customer_automatic_refunds_per_day": "1000.00",
		"agent_tool_calls_per_minute": 120,
		"agent_refunds_per_minute": 10,
	}
}

# The refund burst of RAP-6.1 is left to the risk model (ADR-003), so no hard ceiling
# may stop a refund before the burst is complete.
test_the_refund_ceilings_sit_above_the_refund_burst if {
	settings.velocity.session_refunds_per_hour > settings.refund_burst.more_than
	settings.velocity.agent_refunds_per_minute > settings.refund_burst.more_than
}

# A bank sets its agent ceiling at three times its busiest minute in the last 30
# days, and never below 100 tool calls a minute (ADR-018).
test_the_agent_ceiling_is_not_below_the_floor if {
	settings.velocity.agent_tool_calls_per_minute >= 100
	settings.velocity.agent_tool_calls_per_minute > settings.velocity.session_tool_calls_per_minute
}

test_the_daily_total_is_a_valid_amount_above_the_automatic_limit if {
	cents(settings.velocity.customer_automatic_refunds_per_day) > cents(settings.automatic_refund_limit)
}
