# METADATA
# title: Who may use OPA's API
# description: |
#   OPA runs with --authentication=token and --authorization=basic (Dockerfile), so it
#   asks this rule about every request to its API (US-11a, ADR-009). On Render's free
#   tier every service has a public address, so only a caller that sends OPA_TOKEN as
#   a bearer token may ask for a decision or read or change anything. Only the gateway
#   holds it. The health check needs no token: Docker, Kubernetes, Render and the
#   gateway's and the dashboard's readiness checks all ask GET /health.
#
#   OPA_TOKEN is read from OPA's environment. Without it, or with one shorter than 32
#   characters, nothing but the health check is allowed.
package system.authz

default allow := false

allow if {
	input.method == "GET"
	input.path == ["health"]
}

allow if {
	token := opa.runtime().env.OPA_TOKEN
	count(token) >= 32
	input.identity == token
}
