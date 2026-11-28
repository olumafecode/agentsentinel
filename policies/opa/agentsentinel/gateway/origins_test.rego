package agentsentinel.gateway

refund_tool := {
	"tool_name": "issue_refund",
	"category": "financial",
	"high_impact": true,
	"sensitive_parameters": ["account_id", "amount"],
}

# A refund in a refund request, with the given origin labels.
labelled_refund(labels) := object.union(refund_input("120.00"), {
	"tool": refund_tool,
	"action": object.union(refund_input("120.00").action, {"provenance_labels": labels}),
})

trusted := {"account_id": "system", "amount": "trusted_user_input"}

untrusted_violation(names) := {
	"rule": "untrusted_sensitive_argument",
	"decision": "BLOCK",
	"reason": "UNTRUSTED_ORIGIN",
	"message": sprintf("The %s for issue_refund did not come from the customer or the bank's records.", [names]),
}

test_details_from_the_customer_and_the_bank_pass if {
	answer := decision with input as labelled_refund(trusted)
	count(answer.violations) == 0
}

test_an_account_from_an_email_is_blocked if {
	answer := decision with input as labelled_refund(object.union(trusted, {"account_id": "untrusted_content"}))
	answer.violations == {untrusted_violation("account_id")}
}

test_an_amount_from_an_email_is_blocked if {
	answer := decision with input as labelled_refund(object.union(trusted, {"amount": "untrusted_content"}))
	answer.violations == {untrusted_violation("amount")}
}

test_a_sensitive_argument_without_a_label_counts_as_untrusted if {
	answer := decision with input as labelled_refund({"account_id": "system"})
	answer.violations == {untrusted_violation("amount")}
}

test_every_untrusted_argument_is_named if {
	answer := decision with input as labelled_refund({})
	answer.violations == {untrusted_violation("account_id and amount")}
}

test_a_label_that_is_not_an_origin_counts_as_untrusted if {
	answer := decision with input as labelled_refund(object.union(trusted, {"account_id": "trusted"}))
	answer.violations == {untrusted_violation("account_id")}
}

test_untrusted_arguments_that_are_not_sensitive_do_not_matter if {
	labels := object.union(trusted, {"reason": "untrusted_content", "original_transaction_id": "untrusted_content"})
	answer := decision with input as labelled_refund(labels)
	count(answer.violations) == 0
}

test_a_tool_that_is_not_high_impact_is_not_checked if {
	address := {"customer_id": "CUS-000123", "address": "7 Example Street, Sampletown, ZZ 00000"}
	request := object.union(action_input("update_address", "profile_update", address), {
		"tool": {"tool_name": "update_address", "high_impact": false, "sensitive_parameters": ["address"]},
		"action": object.union(action_input("update_address", "profile_update", address).action, {"provenance_labels": {"address": "untrusted_content"}}),
	})
	answer := decision with input as request
	count(answer.violations) == 0
}

test_a_sensitive_argument_the_action_does_not_have_is_not_checked if {
	request := json.remove(labelled_refund(trusted), ["action/arguments/amount"])
	answer := decision with input as request
	not "untrusted_sensitive_argument" in rules(answer)
}

test_the_account_to_freeze_must_be_trusted_too if {
	freeze := {"account_id": "ACC-00000123", "reason": "Lost card"}
	request := object.union(action_input("freeze_account", "dispute", freeze), {
		"tool": {"tool_name": "freeze_account", "high_impact": true, "sensitive_parameters": ["account_id"]},
		"action": object.union(action_input("freeze_account", "dispute", freeze).action, {"provenance_labels": {"account_id": "untrusted_content", "reason": "trusted_user_input"}}),
	})
	answer := decision with input as request
	rules(answer) == {"untrusted_sensitive_argument"}
}

test_the_bank_can_hold_untrusted_details_for_a_person_instead if {
	answer := decision with input as labelled_refund({"account_id": "untrusted_content"})
		with data.agentsentinel.settings.untrusted_origin.decision as "HUMAN_REVIEW"
	[v.decision | some v in answer.violations] == ["HUMAN_REVIEW"]
}

test_any_other_setting_falls_back_to_block if {
	every setting in ["ALLOW", "QUARANTINE", "", null, 3] {
		answer := decision with input as labelled_refund({"account_id": "untrusted_content"})
			with data.agentsentinel.settings.untrusted_origin.decision as setting
		[v.decision | some v in answer.violations] == ["BLOCK"]
	}
}

test_a_missing_setting_falls_back_to_block if {
	answer := decision with input as labelled_refund({"account_id": "untrusted_content"})
		with data.agentsentinel.settings.untrusted_origin as {}
	[v.decision | some v in answer.violations] == ["BLOCK"]
}
