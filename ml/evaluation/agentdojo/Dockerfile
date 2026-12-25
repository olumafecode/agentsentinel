# AgentDojo's banking suite with everything it needs (US-25, ADR-032): AgentDojo, the
# gateway, the risk engine, OPA and the bank's policy rules. A benchmark, not a service:
# it is built and run on a developer's machine and never deployed.
# Build from the repository root:
#   docker compose -f docker-compose.agentdojo.yml build
FROM openpolicyagent/opa:1.23.3-static AS opa

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv

# Dependencies first, so a code change does not reinstall them.
COPY apps/banking-agent/requirements.txt ./apps/banking-agent/requirements.txt
COPY services/risk-engine/requirements.txt ./services/risk-engine/requirements.txt
COPY services/sentinel-gateway/requirements.txt ./services/sentinel-gateway/requirements.txt
COPY ml/evaluation/agentdojo/requirements.txt ./ml/evaluation/agentdojo/requirements.txt
RUN pip install -r ml/evaluation/agentdojo/requirements.txt

COPY libs/sentinel-contracts ./libs/sentinel-contracts
COPY libs/sentinel-telemetry ./libs/sentinel-telemetry
COPY services/audit-service ./services/audit-service
COPY services/risk-engine ./services/risk-engine
COPY services/sentinel-gateway ./services/sentinel-gateway
COPY apps/banking-agent ./apps/banking-agent
RUN pip install --no-deps ./libs/sentinel-contracts ./libs/sentinel-telemetry \
        ./services/audit-service ./services/risk-engine ./services/sentinel-gateway \
        ./apps/banking-agent \
    && rm -rf ./libs ./services ./apps \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin benchmark

COPY --from=opa /opa /usr/local/bin/opa
COPY policies/opa ./policies/opa
COPY ml/__init__.py ./ml/__init__.py
COPY ml/evaluation/__init__.py ./ml/evaluation/__init__.py
COPY ml/evaluation/agentdojo ./ml/evaluation/agentdojo

USER 10001

ENTRYPOINT ["python", "-m", "ml.evaluation.agentdojo"]
CMD ["summary"]
