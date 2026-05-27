#!/bin/bash
set -e

# Check for invalid parameters
if [ ! -z "$1" ] && [ "$1" != "backend" ] && [ "$1" != "frontend" ]; then
    echo "Usage: $0 [backend|frontend]"
    echo "Options:"
    echo "  (no parameter) - Deploy all services (default)"
    echo "  backend        - Deploy backend only"
    echo "  frontend       - Deploy frontend only"
    exit 1
fi

# Move to the project root directory
cd "$(dirname "$0")/.."

# Standalone defaults (override via env vars when needed)
REMOTE_HOST="${REMOTE_HOST:-root@31.130.148.84}"
REMOTE_PATH="${REMOTE_PATH:-/apps/alloya}"
CI_REGISTRY_IMAGE="${CI_REGISTRY_IMAGE:-ghcr.io/spyker77/alloya}"
export CI_REGISTRY_IMAGE

# Pre-flight: server MUST have .env.prod. First-time setup — copy
# deploy/.env.prod.example to the server, rename to .env.prod, fill real
# values manually. We never ship secrets over the wire from a laptop.
echo "Verifying .env.prod exists on ${REMOTE_HOST}..."
if ! ssh ${REMOTE_HOST} "test -f ${REMOTE_PATH}/.env.prod"; then
    echo "ERROR: ${REMOTE_PATH}/.env.prod is missing on the server."
    echo "       Copy deploy/.env.prod.example there, rename to .env.prod,"
    echo "       and fill real values before re-running this script."
    exit 1
fi

# Build and push containers based on argument (local build is the slow part)
if [ "$1" = "frontend" ]; then
    echo "Building frontend..."
    docker build --platform linux/amd64 -t $CI_REGISTRY_IMAGE/frontend:latest frontend/
    docker push $CI_REGISTRY_IMAGE/frontend:latest
elif [ "$1" = "backend" ]; then
    echo "Building backend..."
    docker build --platform linux/amd64 -t $CI_REGISTRY_IMAGE/backend:latest backend/
    docker push $CI_REGISTRY_IMAGE/backend:latest
else
    echo "Building all services..."
    docker build --platform linux/amd64 -t $CI_REGISTRY_IMAGE/backend:latest backend/
    docker build --platform linux/amd64 -t $CI_REGISTRY_IMAGE/frontend:latest frontend/
    docker push $CI_REGISTRY_IMAGE/backend:latest
    docker push $CI_REGISTRY_IMAGE/frontend:latest
fi

# Copy non-secret deployment files. .env.prod is NEVER scp'd — it stays on
# the server and is rotated in place.
echo "Copying deployment files..."
scp deploy/compose.yml ${REMOTE_HOST}:${REMOTE_PATH}/compose.yml
scp deploy/Caddyfile ${REMOTE_HOST}:${REMOTE_PATH}/Caddyfile
scp deploy/Dockerfile ${REMOTE_HOST}:${REMOTE_PATH}/Dockerfile

# Deploy - pull fresh images and restart changed services
echo "Deploying..."
ssh ${REMOTE_HOST} "cd ${REMOTE_PATH} && docker compose pull --ignore-pull-failures && docker compose up -d --build --remove-orphans"

# Health check for backend (with timeout to prevent infinite loop)
if [ "$1" != "frontend" ]; then
    echo "Waiting for backend to become healthy..."
    timeout=120
    elapsed=0
    while [ $elapsed -lt $timeout ]; do
        status=$(ssh ${REMOTE_HOST} "docker inspect --format '{{.State.Health.Status}}' backend 2>/dev/null || echo 'not_found'")
        echo "Backend health: $status"
        if [ "$status" = "healthy" ]; then
            echo "Backend is healthy!"
            break
        fi
        sleep 5
        elapsed=$((elapsed + 5))
    done

    if [ "$status" != "healthy" ]; then
        echo "Warning: Backend health check timed out after ${timeout}s"
        ssh ${REMOTE_HOST} "cd ${REMOTE_PATH} && docker compose logs --tail=20 backend"
    fi
fi

echo "Deployment complete!"
