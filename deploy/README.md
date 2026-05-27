# Production Deployment

Single-server deployment with Docker Compose + Caddy for **alloya.ru**.

## Setup (One-Time)

1. **Stage the prod secrets file on the server** — never over the wire from a laptop:

   ```bash
   ssh root@31.130.148.84 "mkdir -p /apps/alloya"
   scp deploy/.env.prod.example root@31.130.148.84:/apps/alloya/.env.prod
   ssh root@31.130.148.84 "chmod 600 /apps/alloya/.env.prod && $EDITOR /apps/alloya/.env.prod"
   ```

   Fill real values (`YANDEX_API_KEY`, `YANDEX_FOLDER_ID`, `SECRET_KEY`, `POSTGRES_PASSWORD`,
   `STORAGE_*`, etc.) directly on the server. `deploy.sh` preflights the file's
   presence and refuses to deploy without it.

2. **Login to GitHub Container Registry (GHCR)** on both ends.
   GHCR auth uses a GitHub Personal Access Token (classic) with
   `write:packages` (laptop) / `read:packages` (server) scope — your
   GitHub password does NOT work for `docker login`:

   ```bash
   # Generate at https://github.com/settings/tokens. Stored in $GHCR_PAT.
   echo "$GHCR_PAT" | docker login ghcr.io -u spyker77 --password-stdin
   ssh root@31.130.148.84 "echo \"$GHCR_PAT\" | docker login ghcr.io -u spyker77 --password-stdin"
   ```

## Deploy

```bash
./deploy/deploy.sh           # Everything (default)
./deploy/deploy.sh backend   # Backend only
./deploy/deploy.sh frontend  # Frontend only
```

**What happens:**

1. Build requested image(s) locally (linux/amd64)
2. Push to GitHub Container Registry (GHCR)
3. Copy configs to server (compose.yml, Caddyfile, Dockerfile)
4. Pull all images and restart changed services

## Architecture

```bash
Internet → Caddy:443
              ├─ / → frontend:3000
              ├─ /api/* → backend:8000
              ├─ /docs → backend:8000
              ├─ /openapi.json → backend:8000
              └─ /storage/* → minio:9000

backend:8000 ← db:5432, valkey:6379, minio:9000
              │
              ├─ PostgreSQL: Relational data (users, assistants, calls)
              ├─ Valkey: Caching + pub/sub for live events
              ├─ MinIO: S3-compatible storage for call recordings
              └─ Yandex AI Studio Vector Store: knowledge-base RAG (managed)
```

Only Caddy is exposed publicly (ports 80/443).

## Rate Limiting

Caddy enforces rate limits (per IP) using the `caddy-ratelimit` plugin:

| Endpoint | Limit | Protection |
|----------|-------|------------|
| `/api/auth/login` | 60/minute | Brute force |
| `/api/auth/register` | 30/hour | Spam accounts |
| `/api/calls/dial` | 300/minute | Toll fraud |
| `/api/*` (general) | 3000/minute | DDoS |
| Frontend | 3000/minute | DDoS |

**Adjust limits:** Edit `Caddyfile`, then `docker compose restart caddy`.

## Configuration

Edit `/apps/alloya/.env.prod` **on the server** (the file `compose.yml` reads via
`env_file:`). Keys worth paying attention to:

- **Yandex AI Studio**: `YANDEX_API_KEY`, `YANDEX_FOLDER_ID` — see *Yandex folder isolation* below
- **Security**: `SECRET_KEY` (generate: `python3 -c "import secrets; print(secrets.token_urlsafe(64))"`)
- **Database**: `POSTGRES_PASSWORD`
- **Storage**: `STORAGE_ACCESS_KEY`, `STORAGE_SECRET_KEY`

## Yandex folder isolation — REQUIRED for prod safety

Yandex Cloud's **folder** is the security and billing boundary. Each environment
(prod, staging, dev) MUST use its own folder + its own service account + its own
API key. Without isolation, a developer running `sweep_vector_store_orphans.py
--apply` against the prod folder by accident would delete real customer KB data.

See `deploy/.env.prod.example` for the full template + defaults.

## Troubleshooting

```bash
# View logs
ssh root@31.130.148.84 "cd /apps/alloya && docker compose logs -f backend"

# Check status
ssh root@31.130.148.84 "cd /apps/alloya && docker compose ps"

# Restart service
ssh root@31.130.148.84 "cd /apps/alloya && docker compose restart backend"

# Backup database
ssh root@31.130.148.84 "docker exec db pg_dump -U postgres alloya > backup.sql"
```
