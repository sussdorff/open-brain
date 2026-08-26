# syntax=docker/dockerfile:1.10

# Build stage: install dependencies
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim AS builder

WORKDIR /app

# Copy dependency files first for layer caching
COPY python/pyproject.toml python/uv.lock* ./

# Install dependencies into a virtual environment. The registry credentials are
# BuildKit secrets, available only while each resolution command runs.
RUN --mount=type=secret,id=uv_index_cognovis_username,env=UV_INDEX_COGNOVIS_USERNAME \
    --mount=type=secret,id=uv_index_cognovis_password,env=UV_INDEX_COGNOVIS_PASSWORD \
    uv sync --frozen --no-dev --no-install-project

# Install the project so the declared `ob` console script exists in the runtime image.
COPY python/src ./src
RUN --mount=type=secret,id=uv_index_cognovis_username,env=UV_INDEX_COGNOVIS_USERNAME \
    --mount=type=secret,id=uv_index_cognovis_password,env=UV_INDEX_COGNOVIS_PASSWORD \
    uv sync --frozen --no-dev

# Production stage
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim

WORKDIR /app

# Copy virtual environment from builder
COPY --from=builder /app/.venv /app/.venv

# Copy application source
COPY python/src ./src

# Ensure the venv is on PATH
ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONPATH="/app/src"

# Default CLIENTS_FILE path for Docker (mount a volume or override via env)
ENV CLIENTS_FILE=/app/clients.json

EXPOSE 8091

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8091/health')" || exit 1

CMD ["python", "-m", "open_brain"]
