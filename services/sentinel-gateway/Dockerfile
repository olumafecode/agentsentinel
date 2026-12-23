# Sentinel Gateway image (US-18). Build from the repository root:
#   docker build -f services/sentinel-gateway/Dockerfile -t agentsentinel/sentinel-gateway .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv

# Dependencies first, so a code change does not reinstall them.
COPY services/sentinel-gateway/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt

COPY libs/sentinel-contracts ./libs/sentinel-contracts
COPY libs/sentinel-telemetry ./libs/sentinel-telemetry
COPY services/audit-service ./services/audit-service
COPY services/sentinel-gateway ./services/sentinel-gateway
RUN pip install --no-deps ./libs/sentinel-contracts ./libs/sentinel-telemetry ./services/audit-service ./services/sentinel-gateway \
    && rm -rf ./libs ./services \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin gateway

USER 10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

CMD ["python", "-m", "uvicorn", "sentinel_gateway.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
