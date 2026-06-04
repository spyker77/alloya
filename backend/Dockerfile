FROM python:3.14-slim AS builder

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates && \
    rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv

COPY pyproject.toml uv.lock ./

RUN uv export --frozen --all-groups --format requirements-txt | \
    uv pip install --system --no-cache -r - && \
    rm -rf /root/.cache/uv

FROM python:3.14-slim AS runner

ARG APP_VERSION=0.0.0-dev
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_VERSION=${APP_VERSION}

WORKDIR /app

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    curl \
    ffmpeg \
    ca-certificates && \
    rm -rf /var/lib/apt/lists/* && \
    groupadd --system --gid 1000 app && \
    useradd --system --uid 1000 --gid 1000 --home-dir /app --shell /bin/bash app

COPY --from=builder /usr/local /usr/local

COPY --chown=app:app . ./

RUN chmod +x ./scripts/*.sh && \
    mkdir -p ./output && \
    chown -R app:app ./output

USER app

EXPOSE 8000

CMD ["./scripts/start.sh"]
