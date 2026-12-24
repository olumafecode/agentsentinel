# Tests

Unit tests for shared code today; cross-service, end-to-end and scenario tests as the services arrive.

| | |
|---|---|
| First built in | Every sprint |
| Stories | US-10, US-26, US-27, US-29 and each story's own tests |
| Requirements | NFR-09, NFR-14 |

## What belongs here

- `test_smoke.py`: the backlog loads and every requirement has a Must-have story
- `test_synthetic_schema.py`: the data schema and its rules
- `test_dataset_labeller.py`: the labelling rules R1 to R9 in code, including the worked examples
- `test_dataset.py`: the labelled dataset is the frozen one, split 70/15/15, with every failure mode in every split
- `test_dataset_matches_policy.py`: every label agrees with the bank policy in a real OPA server
- `test_opa_access.py`: OPA, run with its image's own arguments, answers only its health check without `OPA_TOKEN` (US-11a)
- `test_kubernetes_manifests.py` and `test_kubernetes_cluster.py`: the Kubernetes profile runs what Compose runs, configured the same way, and `k8s/cluster.py` runs the right commands without putting a secret on a command line
- `test_render_blueprints.py` and `test_render_deploy.py`: the Render Blueprints run what Compose runs, with every key made by Render or asked for once and none in the repository, and `render/deploy.py` checks Render's default user before anything else, keeps secrets off the command line and checks the deployment as anyone on the internet would see it (US-11a, ADR-027)
- `test_deploy_workflow.py`: the Deploy workflow deploys only a commit whose images were pushed from main and on which CI passed, sets up the database before deploying, then smoke-tests, and gives each step only the settings its command needs (US-11a.4); and the dashboard image carries the commit it was built from, for its footer (US-11a.5)
- `acceptance/`: the acceptance tests (AT-01 to AT-12) against the real gateway, bank, policy, risk engine and explanation service, Vera's active scenarios end to end, the smoke test's two scenarios passing twelve times on one PostgreSQL audit trail (US-11a.4), and two gateway replicas on one database deciding a refund that reaches both once and paying it once (US-23b.1); and the Kubernetes load script, whose copies of one request the gateway decides once (US-23b.2); and one trace following an action through the services, each run as a separate process (US-09.1), what they measure, with the Grafana dashboard's queries checked against it (US-09.2, US-09.3), and what they log about it (US-09.4); and what readiness and the dashboard's health panel say when a dependency stops or never answers (US-09.5); and Vera in live mode, with a mock language model that obeys the instruction hidden in an email and one that does not (US-24)
- Integration, end-to-end and scenario tests from Sprint 1

## Rules for this folder

- Run everything with `python -m pytest -q` (on Windows, `py -m pytest -q`).
- CI runs the same command on every pull request; a failing test blocks the merge.
