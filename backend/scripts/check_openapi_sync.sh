#!/usr/bin/env bash
#
# Pre-commit hook: ensure ``frontend/openapi.json`` + the generated TS
# SDK match the current backend schemas. Runs when any file that can
# affect the OpenAPI surface changes (API routes, Pydantic schemas,
# enums).
#
# Flow:
#   1. Regenerate ``frontend/openapi.json`` via the same ``uv``-backed
#      export path the Makefile uses in docker — locally this relies on
#      ``uv sync`` having been run once.
#   2. Regenerate the hey-api SDK from the refreshed openapi.json.
#   3. Stage the refreshed artefacts so the commit carries the drift
#      in lockstep with the backend change.
#   4. Exit non-zero if the tree differs — the dev is prompted to
#      re-run the commit with the auto-staged changes.
#
# Failure modes:
#   - Missing ``uv`` locally: the hook exits with a helpful message
#     asking the dev to ``uv sync`` in ``backend/`` first.
#   - Missing ``npx`` / node_modules: suggests ``npm ci`` in ``frontend/``.

set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

if ! command -v uv >/dev/null 2>&1; then
  echo "❌ openapi-sync hook needs 'uv'. Install via 'brew install uv' or visit https://docs.astral.sh/uv/" >&2
  exit 1
fi

if [ ! -d frontend/node_modules ]; then
  echo "❌ openapi-sync hook needs frontend deps. Run 'cd frontend && npm ci' first." >&2
  exit 1
fi

# 1. Export the live OpenAPI schema from the backend process (no docker
#    needed — uses the locally-synced virtualenv). Stderr is dropped
#    because pydantic-ai + langchain emit a harmless deprecation
#    warning on Python 3.14 that would otherwise corrupt stdout.
(cd backend && uv run python -m scripts.export_openapi 2>/dev/null) > frontend/openapi.json

# 2. Regenerate the typed TS SDK.
(cd frontend && npx --no-install @hey-api/openapi-ts >/dev/null)

# 3. Stage any diffs so the developer's next commit carries them atomically.
git add frontend/openapi.json frontend/src/lib/api/generated/ 2>/dev/null || true

# 4. If openapi.json drifted, stop the commit and prompt a re-run.
if ! git diff --quiet --cached -- frontend/openapi.json; then
  echo "📦 OpenAPI schema regenerated — staged changes to frontend/openapi.json and the generated SDK."
  echo "   Run 'git commit' again to include them." >&2
  exit 1
fi
