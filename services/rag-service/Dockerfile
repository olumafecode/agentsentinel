# Explanation service image (US-06a). Build from the repository root:
#   docker build -f services/rag-service/Dockerfile -t agentsentinel/rag-service .
#
# The embedding model is downloaded while the image is built, so the service never
# downloads anything when it starts. A machine that cannot reach the model's download
# site can build with --build-arg RAG_EMBEDDING_MODEL=hash, which embeds with the
# deterministic stand-in instead (ADR-019).
FROM python:3.12-slim

ARG RAG_EMBEDDING_MODEL=BAAI/bge-small-en-v1.5

# One thread for ONNX Runtime: a request embeds one short query. ONNX Runtime's
# usage telemetry is off, so it sends nothing and does not try to save a device ID
# on the read-only filesystem.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    OMP_NUM_THREADS=1 \
    ORT_DISABLE_TELEMETRY=1 \
    RAG_EMBEDDING_MODEL=${RAG_EMBEDDING_MODEL} \
    RAG_MODEL_CACHE_DIR=/srv/models \
    RAG_POLICY_DIR=/srv/policy-documents

WORKDIR /srv

# Dependencies first, so a code change does not reinstall them.
COPY services/rag-service/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt

COPY libs/sentinel-contracts ./libs/sentinel-contracts
COPY libs/sentinel-telemetry ./libs/sentinel-telemetry
COPY services/rag-service ./services/rag-service
RUN pip install --no-deps ./libs/sentinel-contracts ./libs/sentinel-telemetry ./services/rag-service \
    && rm -rf ./libs ./services

# The policy documents the service retrieves from and cites, with their README,
# which holds the table the fallback explanation uses.
COPY data/policy-documents ./policy-documents

# The download writes some cache files readable by root only; the service runs as
# another user, so every file in the model folder is made readable.
RUN python -m rag_service download-model \
    && mkdir -p /srv/models \
    && chmod -R a+rX /srv/models \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin rag

# From here on the model is only read from its folder, never fetched.
ENV HF_HUB_OFFLINE=1

USER 10001
EXPOSE 8003

HEALTHCHECK --interval=30s --timeout=3s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8003/healthz', timeout=2)"]

CMD ["python", "-m", "uvicorn", "rag_service.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8003"]
