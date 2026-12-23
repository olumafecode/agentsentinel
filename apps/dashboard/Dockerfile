# Dashboard image (US-03 #183). Build from the repository root:
#   docker build -f apps/dashboard/Dockerfile -t agentsentinel/dashboard .
#
# Server-rendered pages for staff (ADR-022). It needs the approval service, and reads
# the audit trail as audit_reader when AUDIT_READER_DATABASE_URL is set.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    POLICY_DIR=/srv/policy-documents

WORKDIR /srv

# Dependencies first, so a code change does not reinstall them.
COPY apps/dashboard/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt

COPY libs/sentinel-contracts ./libs/sentinel-contracts
COPY libs/sentinel-telemetry ./libs/sentinel-telemetry
COPY apps/dashboard ./apps/dashboard
RUN pip install --no-deps ./libs/sentinel-contracts ./libs/sentinel-telemetry ./apps/dashboard \
    && rm -rf ./libs ./apps \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin dashboard

# The policy sections shown to approvers, with the README's table of which sections
# apply to which reasons.
COPY data/policy-documents ./policy-documents

USER 10001
EXPOSE 8005

# The commit this image was built from, which every page's footer shows (US-11a.5).
# The Images workflow passes it on main; any other build leaves it empty. After the
# code and packages, so a new commit changes nothing above it.
ARG BUILD_SHA=""
ENV BUILD_SHA=${BUILD_SHA}

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8005/healthz', timeout=2)"]

CMD ["python", "-m", "uvicorn", "dashboard.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8005"]
