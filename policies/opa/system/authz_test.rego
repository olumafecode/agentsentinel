# Tests for OPA's access rule. opa.runtime() is replaced so each test sets OPA_TOKEN.
package system.authz

token := "a-token-of-at-least-thirty-two-characters"

decision := {
	"method": "POST",
	"path": ["v1", "data", "agentsentinel", "gateway", "decision"],
	"params": {"provenance": ["true"]},
}

with_token(request, identity) := object.union(request, {"identity": identity})

test_the_health_check_needs_no_token if {
	allow with input as {"method": "GET", "path": ["health"], "params": {"bundles": ["true"]}}
		with opa.runtime as {"env": {"OPA_TOKEN": token}}
}

test_a_decision_without_the_token_is_refused if {
	not allow with input as decision with opa.runtime as {"env": {"OPA_TOKEN": token}}
}

test_a_decision_with_the_token_is_allowed if {
	allow with input as with_token(decision, token)
		with opa.runtime as {"env": {"OPA_TOKEN": token}}
}

test_a_wrong_token_is_refused if {
	not allow with input as with_token(decision, concat("", [token, "x"]))
		with opa.runtime as {"env": {"OPA_TOKEN": token}}
}

test_changing_a_policy_needs_the_token if {
	not allow with input as {"method": "PUT", "path": ["v1", "policies", "x"]}
		with opa.runtime as {"env": {"OPA_TOKEN": token}}
}

test_reading_data_needs_the_token if {
	not allow with input as {"method": "GET", "path": ["v1", "data"]}
		with opa.runtime as {"env": {"OPA_TOKEN": token}}
}

test_the_health_check_by_another_method_needs_the_token if {
	not allow with input as {"method": "POST", "path": ["health"]}
		with opa.runtime as {"env": {"OPA_TOKEN": token}}
}

test_without_opa_token_only_the_health_check_is_allowed if {
	not allow with input as with_token(decision, token) with opa.runtime as {"env": {}}
}

test_a_short_opa_token_is_never_accepted if {
	not allow with input as with_token(decision, "short")
		with opa.runtime as {"env": {"OPA_TOKEN": "short"}}
}
