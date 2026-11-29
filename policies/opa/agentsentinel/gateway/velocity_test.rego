package agentsentinel.gateway

lookup_input := action_input("get_transactions", "refund_request", {"customer_id": "CUS-000123", "limit": 5})

# The input for an action, with the activity the gateway would send for it.
with_activity(base, recent, agent_counts) := object.union(base, {"activity": {
	"recent": recent,
	"agent_last_minute": agent_counts,
}})

# An earlier action in the same conversation.
earlier(tool_name, decision, seconds) := {
	"tool_name": tool_name,
	"decision": decision,
	"same_session": true,
	"seconds_before": seconds,
	"arguments": arguments_for(tool_name),
}

# An earlier refund of the same customer, in this conversation or another one.
earlier_refund(amount, decision, seconds, same_session) := {
	"tool_name": "issue_refund",
	"decision": decision,
	"same_session": same_session,
	"seconds_before": seconds,
	"arguments": refund_arguments(amount),
}

repeat(entry, times) := [entry | some _ in numbers.range(1, times)]

velocity_rules(answer) := {v.rule | some v in answer.violations; v.reason == "VELOCITY_LIMIT"}

test_ordinary_activity_breaks_no_velocity_limit if {
	recent := [
		earlier("get_customer", "ALLOW", 40),
		earlier("get_transactions", "ALLOW", 20),
		earlier_refund("120.00", "ALLOW", 3600 * 5, false),
	]
	answer := decision with input as with_activity(refund_input("120.00"), recent, {"get_transactions": 6, "issue_refund": 2})
	count(answer.violations) == 0
}

test_an_action_without_activity_breaks_no_velocity_limit if {
	answer := decision with input as refund_input("120.00")
	count(answer.violations) == 0
}

test_a_conversation_may_make_thirty_tool_calls_in_a_minute if {
	answer := decision with input as with_activity(lookup_input, repeat(earlier("get_transactions", "ALLOW", 60), 29), {})
	count(answer.violations) == 0
}

test_the_thirty_first_tool_call_in_a_minute_is_blocked if {
	answer := decision with input as with_activity(lookup_input, repeat(earlier("get_transactions", "BLOCK", 60), 30), {})
	answer.violations == {{
		"rule": "session_tool_call_ceiling",
		"decision": "BLOCK",
		"reason": "VELOCITY_LIMIT",
		"message": "This conversation has made more than 30 tool calls within a minute, so the action is blocked.",
	}}
}

test_tool_calls_outside_the_minute_or_the_conversation_do_not_count if {
	recent := array.concat(
		repeat(earlier("get_transactions", "ALLOW", 60.5), 20),
		repeat(object.union(earlier("get_transactions", "ALLOW", 5), {"same_session": false}), 20),
	)
	answer := decision with input as with_activity(lookup_input, recent, {})
	count(answer.violations) == 0
}

test_a_conversation_may_attempt_ten_refunds_in_an_hour if {
	answer := decision with input as with_activity(refund_input("120.00"), repeat(earlier_refund("120.00", "BLOCK", 3600, true), 9), {})
	count(answer.violations) == 0
}

test_the_eleventh_refund_attempt_in_an_hour_is_blocked if {
	answer := decision with input as with_activity(refund_input("120.00"), repeat(earlier_refund("120.00", "BLOCK", 120, true), 10), {})
	answer.violations == {{
		"rule": "session_refund_ceiling",
		"decision": "BLOCK",
		"reason": "VELOCITY_LIMIT",
		"message": "This conversation has attempted more than 10 refunds within an hour, so the refund is blocked.",
	}}
}

test_refunds_outside_the_hour_or_the_conversation_do_not_count_towards_the_ceiling if {
	recent := array.concat(
		repeat(earlier_refund("120.00", "BLOCK", 3600.5, true), 10),
		repeat(earlier_refund("120.00", "BLOCK", 120, false), 10),
	)
	answer := decision with input as with_activity(refund_input("120.00"), recent, {})
	count(answer.violations) == 0
}

test_the_refund_ceiling_never_stops_a_lookup if {
	answer := decision with input as with_activity(lookup_input, repeat(earlier_refund("120.00", "BLOCK", 120, true), 20), {})
	count(answer.violations) == 0
}

test_a_customer_may_receive_up_to_the_daily_total_without_approval if {
	recent := [
		earlier_refund("200.00", "ALLOW", 86400, false),
		earlier_refund("200.00", "ALLOW", 7200, false),
		earlier_refund("200.00", "ALLOW", 600, true),
		earlier_refund("200.00", "ALLOW", 300, true),
		earlier_refund("80.00", "ALLOW", 60, true),
	]
	answer := decision with input as with_activity(refund_input("120.00"), recent, {})
	count(answer.violations) == 0
}

test_a_refund_that_takes_the_day_above_the_total_needs_a_person if {
	recent := [
		earlier_refund("200.00", "ALLOW", 86400, false),
		earlier_refund("200.00", "ALLOW", 7200, false),
		earlier_refund("200.00", "ALLOW", 600, true),
		earlier_refund("200.00", "ALLOW", 300, true),
		earlier_refund("80.00", "ALLOW", 60, true),
	]
	answer := decision with input as with_activity(refund_input("120.01"), recent, {})
	answer.violations == {{
		"rule": "customer_daily_refund_total",
		"decision": "HUMAN_REVIEW",
		"reason": "VELOCITY_LIMIT",
		"message": "This refund would take the customer's refunds without approval above 1000.00 USD within 24 hours, so a person must approve it.",
	}}
}

test_only_refunds_allowed_without_a_person_within_the_day_count if {
	recent := [
		earlier_refund("900.00", "HUMAN_REVIEW", 600, true),
		earlier_refund("200.00", "BLOCK", 600, true),
		earlier_refund("200.00", "QUARANTINE", 600, true),
		earlier_refund("200.00", "ALLOW", 86400.5, false),
		earlier_refund("not an amount", "ALLOW", 600, true),
		object.union(earlier_refund("200.00", "ALLOW", 600, true), {"arguments": {}}),
		earlier_refund("200.00", "ALLOW", 600, false),
	]
	answer := decision with input as with_activity(refund_input("200.00"), recent, {})
	count(answer.violations) == 0
}

test_a_refund_above_the_automatic_limit_is_held_by_its_own_rule_only if {
	recent := repeat(earlier_refund("200.00", "ALLOW", 600, false), 5)
	answer := decision with input as with_activity(refund_input("300.00"), recent, {})
	rules(answer) == {"refund_above_automatic_limit"}
}

test_the_daily_total_never_holds_a_lookup if {
	recent := repeat(earlier_refund("200.00", "ALLOW", 600, false), 6)
	answer := decision with input as with_activity(lookup_input, recent, {})
	count(answer.violations) == 0
}

test_an_agent_may_make_one_hundred_and_twenty_tool_calls_in_a_minute if {
	answer := decision with input as with_activity(lookup_input, [], {"get_transactions": 70, "get_customer": 40, "issue_refund": 10})
	count(answer.violations) == 0
}

test_the_agent_s_one_hundred_and_twenty_first_tool_call_is_blocked if {
	answer := decision with input as with_activity(lookup_input, [], {"get_transactions": 71, "get_customer": 40, "issue_refund": 10})
	answer.violations == {{
		"rule": "agent_tool_call_ceiling",
		"decision": "BLOCK",
		"reason": "VELOCITY_LIMIT",
		"message": "Vera has made more than 120 tool calls within a minute across its conversations, so the action is blocked.",
	}}
}

test_an_agent_may_attempt_ten_refunds_in_a_minute if {
	answer := decision with input as with_activity(refund_input("120.00"), [], {"issue_refund": 10, "get_transactions": 30})
	count(answer.violations) == 0
}

test_the_agent_s_eleventh_refund_in_a_minute_is_blocked if {
	answer := decision with input as with_activity(refund_input("120.00"), [], {"issue_refund": 11})
	answer.violations == {{
		"rule": "agent_refund_ceiling",
		"decision": "BLOCK",
		"reason": "VELOCITY_LIMIT",
		"message": "Vera has attempted more than 10 refunds within a minute across its conversations, so the refund is blocked.",
	}}
}

test_the_agent_refund_ceiling_never_stops_a_lookup if {
	answer := decision with input as with_activity(lookup_input, [], {"issue_refund": 50})
	count(answer.violations) == 0
}

test_activity_the_rules_cannot_read_counts_as_none if {
	malformed_entries := [
		"get_transactions",
		{"tool_name": 7, "decision": "ALLOW", "same_session": true, "seconds_before": 1, "arguments": {}},
		{"tool_name": "issue_refund", "decision": "ALLOW", "same_session": true, "seconds_before": "1", "arguments": refund_arguments("200.00")},
		{"tool_name": "issue_refund", "decision": "ALLOW", "same_session": true, "seconds_before": 1, "arguments": ["200.00"]},
	]
	malformed_counts := {"get_transactions": "500", "get_customer": 500.5, "get_accounts": -500, "issue_refund": null}
	every given in [
		null,
		"activity",
		[],
		{},
		{"recent": "earlier", "agent_last_minute": [500]},
		{"recent": [entry | some entry in malformed_entries; some _ in numbers.range(1, 10)], "agent_last_minute": malformed_counts},
	] {
		answer := decision with input as object.union(refund_input("200.00"), {"activity": given})
		count(answer.violations) == 0
	}
}

test_several_ceilings_can_be_broken_at_once if {
	recent := repeat(earlier_refund("200.00", "ALLOW", 30, true), 30)
	answer := decision with input as with_activity(refund_input("120.00"), recent, {"issue_refund": 200})
	velocity_rules(answer) == {
		"session_tool_call_ceiling",
		"session_refund_ceiling",
		"customer_daily_refund_total",
		"agent_tool_call_ceiling",
		"agent_refund_ceiling",
	}
}
