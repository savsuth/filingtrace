# One Python image for api, pipeline and migrate. Build context: repository root.
FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /uvx /bin/

# UV_NO_CACHE: the image needs the installed packages only. uv's download cache, kept in the
# layer, made it 414 MB larger.
ENV UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1

WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/alembic.ini ./
COPY backend/src ./src
RUN uv sync --frozen --no-dev --no-editable
COPY config /app/config

# Build provenance (ADR 0001 revision 8, section 3.1). CI passes the commit and a clean-tree
# flag, with BUILD_SOURCE=ci only for a push to main and local otherwise; deploy/build.sh
# passes BUILD_SOURCE=local. BUILD_SOURCE is an unverified build argument: this file is not
# a signed attestation. Without arguments the file records no SHA, and pipeline runs from
# this image refuse to start. The file is root-owned and read-only for the runtime user.
ARG GIT_SHA=""
ARG GIT_DIRTY="true"
ARG BUILD_SOURCE="local"
LABEL org.opencontainers.image.revision="${GIT_SHA}"
RUN /app/.venv/bin/python -m weekly_intel.provenance write-build-info \
        --out /app/BUILD_INFO.json --lockfile /app/backend/uv.lock \
        --git-sha "${GIT_SHA}" --git-dirty "${GIT_DIRTY}" --build-source "${BUILD_SOURCE}" \
    && chown root:root /app/BUILD_INFO.json && chmod 0444 /app/BUILD_INFO.json

# /data/edgar is edgartools' EDGAR_LOCAL_DATA_DIR (collect/edgar_setup.py), kept apart
# from the document store and from the runtime user's home.
# /data/sec, the SEC ledger, is deliberately not created: it exists only when the host's
# state directory is mounted there (deploy/compose.sec.yaml). Without the mount, a real run
# finds no directory and is refused, and the runtime user cannot create one under /data, so
# a container never starts a ledger of its own (docs/spikes/real-execution.md section 6).
# /data/own is where deploy/compose.own.yaml mounts the volume of a person's own copy. A new
# volume takes this owner and mode. There, wi setup makes the ledger, once a person agreed.
RUN useradd --system --uid 10001 --no-create-home app \
    && mkdir -p /data/documents /data/edgar && chown app /data/documents /data/edgar \
    && mkdir -m 700 /data/own && chown app /data/own
USER app
ENV PATH=/app/.venv/bin:$PATH \
    WI_CONFIG_DIR=/app/config \
    WI_DOCUMENTS_DIR=/data/documents \
    WI_EDGAR_DATA_DIR=/data/edgar \
    WI_SEC_STATE_DIR=/data/sec
EXPOSE 8000
CMD ["uvicorn", "weekly_intel.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
