# Risk engine image (US-04.3). Build from the repository root:
#   docker build -f services/risk-engine/Dockerfile -t agentsentinel/risk-engine .
FROM python:3.12-slim

# One thread for the numerical libraries: a request scores one action, and the web
# server already runs requests side by side.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1

WORKDIR /srv

# Dependencies first, so a code change does not reinstall them.
COPY services/risk-engine/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt

COPY libs/sentinel-contracts ./libs/sentinel-contracts
COPY libs/sentinel-telemetry ./libs/sentinel-telemetry
COPY services/risk-engine ./services/risk-engine
RUN pip install --no-deps ./libs/sentinel-contracts ./libs/sentinel-telemetry ./services/risk-engine \
    && rm -rf ./libs ./services \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin risk

USER 10001
EXPOSE 8002

HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8002/healthz', timeout=2)"]

CMD ["python", "-m", "uvicorn", "risk_engine.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8002"]
