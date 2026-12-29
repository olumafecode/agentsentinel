"""AgentDojo's banking suite, without and with AgentSentinel (US-25, ADR-032).

suite.py      which tasks and attacks are run, and AgentDojo's bank as the gateway sees it
setups.py     Setups A, B and C: how a tool call is carried out in each
agents.py     who makes the calls: a live language model, or a script that always obeys
benchmark.py  runs one conversation at a time and records it
results.py    adds the records up; it needs no AgentDojo
report.py     writes the tables and charts of docs/results/agentdojo.md
"""
