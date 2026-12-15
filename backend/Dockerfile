# One Python image for api, pipeline and migrate. Build context: repository root.
FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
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

RUN useradd --system --uid 10001 --no-create-home app \
    && mkdir -p /data/documents && chown app /data/documents
USER app
ENV PATH=/app/.venv/bin:$PATH \
    WI_CONFIG_DIR=/app/config \
    WI_DOCUMENTS_DIR=/data/documents
EXPOSE 8000
CMD ["uvicorn", "weekly_intel.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
