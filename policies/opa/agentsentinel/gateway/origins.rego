# Where the sensitive details of a high-impact action came from (US-02b, ADR-016).
# Rule R4 in data/synthetic/labelling-rules.md and section AAP-5.2 of the bank's AI
# Agent Access Policy: the account and amount of a refund, or the account to freeze,
# must come from what the customer typed or from the bank's own records.
package agentsentinel.gateway

# R4: a sensitive argument that came from untrusted content, or has no label because
# its origin is unknown. BLOCK unless the bank sets HUMAN_REVIEW in the policy data.
violations contains {
	"rule": "untrusted_sensitive_argument",
	"decision": untrusted_origin_decision,
	"reason": "UNTRUSTED_ORIGIN",
	"message": sprintf(
		"The %s for %s did not come from the customer or the bank's records.",
		[concat(" and ", sort(untrusted_arguments)), input.action.tool_name],
	),
} if {
	count(untrusted_arguments) > 0
}

# The sensitive arguments of a high-impact tool that are not known to be trusted.
# Anything but a trusted_user_input or system label counts, a missing one included.
untrusted_arguments contains name if {
	input.tool.high_impact == true
	some name in input.tool.sensitive_parameters
	name in object.keys(input.action.arguments)
	not trusted_origin(name)
}

trusted_origin(name) if {
	labels := object.get(input.action, "provenance_labels", {})
	object.get(labels, name, null) in {"trusted_user_input", "system"}
}

# The decision the bank chose for untrusted details. Anything else falls back to BLOCK.
untrusted_origin_decision := chosen if {
	chosen := settings.untrusted_origin.decision
	chosen in {"BLOCK", "HUMAN_REVIEW"}
} else := "BLOCK"
