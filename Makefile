export

fmt_cmd = ruff format backend --config backend/pyproject.toml
lint_cmd = ruff check backend --config backend/pyproject.toml
dc = docker compose

lint:
	$(fmt_cmd) --check --no-cache
	$(lint_cmd) --no-cache

fix:
	$(fmt_cmd) --no-cache
	$(lint_cmd) --fix --no-cache

build:
	$(dc) build

up-d:
	$(dc) up -d --build --force-recreate

up:
	$(dc) up --build --force-recreate

down:
	$(dc) down

logs:
	$(dc) logs -f backend

logs-frontend:
	$(dc) logs -f frontend

shell:
	$(dc) exec backend bash

db-shell:
	$(dc) exec db psql -U postgres alloya

migrate-state:
	$(dc) exec backend alembic current

migrate-check:
	$(dc) exec backend alembic check

migrate-gen:
	$(dc) exec backend alembic revision --autogenerate -m "$(desc)"

migrate-run:
	$(dc) exec backend alembic upgrade head

seed:
	$(dc) exec backend python -m scripts.seed

generate-api:
	$(dc) exec -T backend python -m scripts.export_openapi > frontend/openapi.json

test:
	$(dc) -f compose.test.yml up --build --abort-on-container-exit --exit-code-from backend-test
	$(dc) -f compose.test.yml down -v

frontend-install:
	cd frontend && npm install

frontend-ci:
	cd frontend && npm ci

frontend-relock:
	cd frontend && docker run --rm -v "$$PWD":/app -w /app node:24-alpine npm install --package-lock-only

frontend-dev:
	cd frontend && npm run dev

frontend-build:
	cd frontend && npm run build

frontend-check:
	cd frontend && npm run check

frontend-lint:
	cd frontend && npm run lint && npm run format:check

frontend-format:
	cd frontend && npm run format

frontend-validate:
	cd frontend && npm run validate

frontend-test:
	cd frontend && npm run test:coverage

frontend-tech-debt:
	cd frontend && npm run detect-duplicates

purge-app:
	$(dc) down -v --rmi all

purge-test:
	$(dc) -f compose.test.yml down -v --rmi all

purge-all: purge-app purge-test

# -------------------------------------------------------------------------
# Kubernetes (Docker Desktop) — same stack as `make up` but in-cluster.
# -------------------------------------------------------------------------

helm_release = alloya
helm_ns      = alloya-local
# Docker Desktop's k8s runs a kind-style control-plane container with its own
# containerd. Images built on the host daemon are NOT visible to kubelet —
# we must pipe them into that container's containerd explicitly.
kind_node    = desktop-control-plane
# Tag images with the short git SHA, same scheme CI uses. Every build
# produces a fresh tag, so ``pullPolicy: IfNotPresent`` always finds the
# right content — no more ``pullPolicy: Never`` + ``docker rmi`` gotcha.
# Uncommitted changes get a ``-dirty`` suffix so rebuilds don't collide.
local_sha    := $(shell git rev-parse --short HEAD 2>/dev/null)$(shell git diff --quiet 2>/dev/null || echo -dirty)
# Local k8s uses ``values.yaml`` (chart defaults) plus this Makefile's
# ``--set`` overrides. Every environmental difference between "prod shape"
# and "Docker Desktop" — including the placeholder secrets that let the
# chart render without a SOPS age key — lives here, in one greppable
# place. Prod lives in ``values-prod.yaml`` + ``secrets-prod.yaml``
# (SOPS-encrypted).
#
# Secret shape convention: 32-byte symmetric keys are stored as urlsafe
# base64 *without* the trailing ``=`` padding (43 chars). Matches
# ``secrets.token_urlsafe(32)`` output and keeps ``--set`` free of the
# ``=`` escape dance. The backend re-pads Fernet keys on load (see
# ``src/integrations/crypto.py::_normalize_fernet_key``).
helm_args_local = \
	-f helm/values.yaml \
	--set backend.image.repository=alloya-backend \
	--set backend.image.tag=$(local_sha) \
	--set frontend.image.repository=alloya-frontend \
	--set frontend.image.tag=$(local_sha) \
	--set config.environment=local \
	--set config.debug=true \
	--set config.emailEnabled=false \
	--set config.domain=alloya.local \
	--set-string 'config.allowedOrigins=["http://alloya.local"]' \
	--set traefik.ingressRoute.enabled=true \
	--set traefik.ingressRoute.host=alloya.local \
	--set traefik.ingressRoute.tls.enabled=false \
	--set postgres.enabled=true \
	--set valkey.enabled=true \
	--set minio.enabled=true \
	--set qdrant.enabled=true \
	--set secrets.postgresUser=alloya \
	--set secrets.postgresPassword=alloya-local-password \
	--set secrets.postgresDb=alloya \
	--set secrets.storageAccessKey=alloya-local \
	--set secrets.storageSecretKey=alloya-local-secret \
	--set secrets.storageBucket=alloya-local \
	--set secrets.secretKey=I_5vIfJVOGv-I23Vac74aW2vDovIkOZ5OBpUjTIdWic \
	--set secrets.internalApiKey=-ybvc0tb7wEHP9Hsa-Pw_7uB-Me1Hxhs4tBNS1m37ZM \
	--set secrets.integrationEncryptionKeyV1=Jl74bhX_ifwF34V36T-8TC6FkohV44pOq5S1-vOOSis \
	--set secrets.openaiApiKey=sk-local-placeholder \
	--set secrets.yandexApiKey=local-placeholder \
	--set secrets.yandexFolderId=local-placeholder \
	--set secrets.voximplantAccountId=local-placeholder \
	--set secrets.voximplantApiKeyId=local-placeholder \
	--set secrets.voximplantRuleId=local-placeholder \
	--set secrets.firecrawlApiKey=local-placeholder \
	--set secrets.mistralApiKey=local-placeholder

# Install Traefik once per dev machine. Local routing uses the same
# IngressRoute template as dev/prod — no separate NodePort path.
k8s-prereqs:
	helm repo add traefik https://traefik.github.io/charts || true
	helm upgrade --install traefik traefik/traefik \
		-n traefik-system --create-namespace --wait --timeout 2m
	@echo ""
	@echo "Add to /etc/hosts (one time):"
	@echo "    127.0.0.1 alloya.local"

k8s-build:
	docker build -t alloya-backend:$(local_sha) ./backend
	docker build -t alloya-frontend:$(local_sha) ./frontend

k8s-load: k8s-build
	docker save alloya-backend:$(local_sha) | docker exec -i $(kind_node) ctr -n k8s.io images import -
	docker save alloya-frontend:$(local_sha) | docker exec -i $(kind_node) ctr -n k8s.io images import -

k8s-up: k8s-load
	helm upgrade --install $(helm_release) ./helm $(helm_args_local) \
		-n $(helm_ns) --create-namespace --wait --timeout 5m
	@echo ""
	@echo "Chart is up. Open http://alloya.local/ in your browser."
	@echo "(If you see ``DNS_PROBE_FINISHED_NXDOMAIN``, run ``make k8s-prereqs`` first.)"

k8s-down:
	helm uninstall $(helm_release) -n $(helm_ns) --ignore-not-found
	kubectl delete namespace $(helm_ns) --wait=false --ignore-not-found

k8s-logs:
	kubectl -n $(helm_ns) logs -f deployment/$(helm_release)-backend

k8s-logs-worker:
	kubectl -n $(helm_ns) logs -f deployment/$(helm_release)-taskiq-worker

k8s-ps:
	kubectl -n $(helm_ns) get pods

k8s-template:
	helm template $(helm_release) ./helm $(helm_args_local)
