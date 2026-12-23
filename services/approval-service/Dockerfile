# Approval service image (US-03). Build from the repository root:
#   docker build -f services/approval-service/Dockerfile -t agentsentinel/approval-service .
#
# The same image runs the service and its one-shot setup:
#   python -m approval_service setup   create the approvals schema and the seeded staff
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv

# Dependencies first, so a code change does not reinstall them.
COPY services/approval-service/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt

COPY libs/sentinel-contracts ./libs/sentinel-contracts
COPY libs/sentinel-telemetry ./libs/sentinel-telemetry
COPY services/approval-service ./services/approval-service
RUN pip install --no-deps ./libs/sentinel-contracts ./libs/sentinel-telemetry ./services/approval-service \
    && rm -rf ./libs ./services \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin approvals

USER 10001
EXPOSE 8004

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8004/healthz', timeout=2)"]

CMD ["python", "-m", "uvicorn", "approval_service.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8004"]
