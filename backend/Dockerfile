FROM python:3.14.10-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /bin/uv

COPY pyproject.toml uv.lock ./

RUN uv export --frozen --all-groups --format requirements-txt | \
    uv pip install --system --no-cache --only-binary=:all: -r - && \
    rm -rf /root/.cache/uv

ARG EOU_MODEL_SHA256=ab8dc64b88713f90b571c15b714bd1330e6c883cad8763dacf65c9376dc539be
ADD --checksum=sha256:${EOU_MODEL_SHA256} \
    https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/f766f81d3cfdf7737ac64aad813d91bbfd56bf93/smart-turn-v3.2-gpu.onnx \
    /usr/local/share/alloya/smart-turn-v3.2.onnx

RUN chmod 0644 /usr/local/share/alloya/smart-turn-v3.2.onnx

ARG SPEECH_GATE_MODEL_SHA256=1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3
ADD --checksum=sha256:${SPEECH_GATE_MODEL_SHA256} \
    https://raw.githubusercontent.com/snakers4/silero-vad/60b7ffa243625ebdc1070275a29f18c87843786a/src/silero_vad/data/silero_vad.onnx \
    /usr/local/share/alloya/silero-vad.onnx

RUN chmod 0644 /usr/local/share/alloya/silero-vad.onnx

FROM mwader/static-ffmpeg:9.1 AS ffmpeg

FROM python:3.14.10-slim AS runner

ARG APP_VERSION=0.0.0-dev
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=UTC \
    OMP_NUM_THREADS=1 \
    APP_VERSION=${APP_VERSION}

WORKDIR /app

RUN apt-get update && \
    apt-get upgrade -y && \
    apt-get install -y --no-install-recommends \
    curl \
    ca-certificates && \
    rm -rf /var/lib/apt/lists/* && \
    groupadd --system --gid 1000 app && \
    useradd --system --uid 1000 --gid 1000 --home-dir /app --shell /bin/bash app

COPY --from=builder /usr/local /usr/local
COPY --from=ffmpeg /ffmpeg /usr/local/bin/ffmpeg

RUN python -m pip uninstall --yes pre-commit virtualenv pip && \
    rm -rf /usr/local/lib/python3.14/ensurepip

COPY --chown=app:app . ./

RUN chmod +x ./scripts/*.sh && \
    mkdir -p ./output && \
    chown -R app:app ./output

USER app

EXPOSE 8000

CMD ["./scripts/start.sh"]
