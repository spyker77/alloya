# Alloya Helm chart

Single chart deploying `backend` + `frontend` + `taskiq-worker` + `taskiq-scheduler`,
plus the LiveKit `dispatcher` when `livekit.enabled` (prod sets it true); `livekit-server`
and `livekit-sip` render in-cluster only when `livekit.server.inCluster`.
Infra (Postgres / Valkey / SeaweedFS) runs in-cluster for local smoke tests
and points at managed services (Timeweb now, Yandex later) in prod. Knowledge-base
retrieval uses Yandex AI Studio Vector Store directly.

## Layout

```bash
helm/
├── Chart.yaml
├── values.yaml          # chart defaults, non-secret
├── values-prod.yaml     # prod overrides (managed infra, ingress, HPA)
├── values-traefik.yaml  # one-time Traefik install, not part of the release
├── secrets-prod.example.yaml  # template; real secrets-prod.yaml is gitignored
└── templates/
    ├── _helpers.tpl     # labels, security contexts, topology spread, SA names
    ├── pdb.yaml         # PodDisruptionBudgets (backend / worker / frontend)
    ├── backend/         # Deployment + Service + ConfigMap + Secret + HPA + migrate Job
    ├── frontend/        # Deployment + Service + ConfigMap + HPA
    ├── taskiq/          # worker + scheduler Deployments + worker HPA
    ├── livekit/         # dispatcher (+ IngressRoute) + Secret + NetworkPolicy; server/sip/ConfigMap in-cluster only
    ├── rbac/            # one ServiceAccount per workload
    ├── postgres/        # StatefulSet + Service + Secret (in-cluster only)
    ├── valkey/          # StatefulSet + Service (in-cluster only)
    ├── storage/         # Single-node SeaweedFS StatefulSet + Service + Secret + IngressRoute
    └── ingress/         # Traefik IngressRoute + middlewares + cert-manager Certificate
```

Local k8s reuses `values.yaml` plus `--set` overrides from the Makefile —
all local knobs (shape, infra toggles, placeholder credentials) live in
one variable (`helm_args_local`) so there's a single place to grep.

Edge rate limiting lives in the Traefik IngressRoute (`ingress/ingressroute.yaml`) as per-zone middlewares (auth login/register/password, dial, demo, knowledge sync, contact form, global). Backend and worker HPAs use a 60s scale-up window (ride out restart spikes) and 600s scale-down (graceful drain).

## Provisioning managed infra (console)

In prod the chart points at **managed** services. These are a handful of
set-once resources, so create them in the cloud console (Timeweb now, Yandex
later) — no IaC needed — and feed their endpoints into `secrets-prod.yaml`.

Create: managed **Kubernetes** cluster + node pool, managed **PostgreSQL**,
managed **Redis/Valkey**, an **S3 bucket** + access keys.

### Node pool sizing

`values-prod.yaml` ships the **HA profile**: every user-facing service runs 2
replicas (HPA floor 2) with PDBs + topology spread, so a single pod/node loss is
never an outage. That HA posture sets the cluster floor:

- **2 nodes** minimum (so the two replicas land on different nodes, and a node
  upgrade can drain one while the other serves).
- **8 GB RAM / node** is the practical floor. CPU is comfortable at 2 vCPU/node
  (the backend is a single uvicorn worker ≈ 1 core/pod — see load notes below),
  but **RAM is the binding constraint**: 2× backend (1Gi) + 2× worker (512Mi) +
  2× frontend (128Mi) + scheduler, *plus* the `maxSurge: 1` rolling deploy needs
  ~1Gi of free headroom to land the surge pod. On 4 GB nodes that surge often
  can't schedule and the rollout stalls. 8 GB removes the tightness.
- A 2×(2 vCPU / 4 GB) pool only fits the **single-replica** launch profile
  (HPA floor 1, PDB/spread off) — not the HA profile above.

Wire into `secrets-prod.yaml`:

| secret | value |
| --- | --- |
| `databaseUrl` | `postgresql+asyncpg://USER:PASS@HOST:PORT/DB` |
| `redisUrl` | `redis://:PASS@HOST:6379/0` |
| `storageEndpoint` | Timeweb `https://s3.twcstorage.ru` · Yandex `https://storage.yandexcloud.net` |
| `storageBucket` / `storageAccessKey` / `storageSecretKey` | from the bucket |

> Recordings/avatars are served to the browser as short-lived **presigned URLs straight from object
> storage** (no proxy). Managed S3 (`storage.enabled=false`) needs nothing extra — the bucket host is
> browser-reachable. For in-cluster SeaweedFS (local), set `storage.publicHost` to a browser-reachable ingress
> host so the backend signs URLs for it (the chart adds a storage `IngressRoute`); the `make k8s-up` target
> uses `storage.alloya.local` — add it to `/etc/hosts` next to `alloya.local`.

Local storage is one `weed mini` process, not an HA storage cluster. Its credentials and initial bucket
come from the existing storage secrets; no separate bootstrap job or client image is required. The
console is ClusterIP-only, and the S3 ingress preserves the signed Host. WebDAV, table catalogs and
upstream telemetry are disabled. Keep the image digest aligned with both Compose files. See the root
README for the copy-and-verify procedure when replacing existing local MinIO volumes.

Per-cloud notes:

- **TLS** (`config.databaseSsl`): Yandex mandates it → `"require"` (→ `verify-full`
  once the Yandex CA is mounted); Timeweb over the private VPC → `""`.
- **Connection budget** (each backend/worker *process* opens up to `pool_size 10
  - max_overflow 20 = 30`): HA floor`(2 backend + 2 worker) × 30 = 120`; full HPA
  scale`(3+3) × 30 = 180`, plus replication/admin/migrate-job connections.
  - **Timeweb**: default `max_connections` is **200** (editable 1–262143 on any
    tier above the 1 CPU/1 GB minimum; the minimum tier locks it). 120 fits with
    headroom; raise it toward 300 before relying on full HPA scale. **No built-in
    pooler** — add an in-cluster PgBouncer (transaction mode) only if you grow
    past a raised `max_connections`, not as a launch prerequisite.
  - **Yandex**: has a built-in pooler — point `databaseUrl` at its `:6432` endpoint.
  - App-side alternative: lower `pool_size`/`max_overflow` in `infrastructure/db.py`
    (hardcoded today) if you want to cap per-pod connections instead.
- **CNI**: choose **calico** (enforces NetworkPolicy; flannel doesn't).

## Secrets

Secrets are **never committed** — not even encrypted. Two sources:

- **CI deploy:** the whole `secrets:` block lives in one GitHub Actions Secret
  (`SECRETS_PROD_YAML`, in the `prod` Environment); the deploy job writes it to a
  temp file and `-f`s it into helm.
- **Manual deploy:** `cp secrets-prod.example.yaml secrets-prod.yaml`
  (gitignored), fill real values, pass `-f helm/secrets-prod.yaml`.

Values come from the managed infra you provision (above) plus your provider API
keys; local smoke tests use the placeholders in the Makefile's `helm_args_local`.
The GitHub `prod` Environment is the source of truth — keep a break-glass backup
in a password manager (MFA), and on a leak rotate at the provider and update both
the GitHub Secret and your local `secrets-prod.yaml`.

### Text model selection

`backend/src/ai/models.py:TEXT_MODEL` selects `deepseek-v4.1-flash` on Yandex
in the application source. There is no model setting in Helm or the environment.
The backend, workers and scheduler must use the same release image. Yandex uses
`secrets.yandexApiKey` and `secrets.yandexFolderId` for primary text generation,
recognition, synthesis and knowledge retrieval. The bounded Selectel fallback
uses `secrets.selectelApiKey` and requires an active Selectel account.

Drain active calls before an authorized model cutover and verify the selected
model in every new process. A rollback uses the earlier application image and
its provider credentials. Source selection does not deploy the release or
establish behavioral equivalence. See [voice qualification](../docs/voice.md#native-conversation-runtime)
and the current [behavior matrix](../backend/tests/BEHAVIOUR_MATRIX.md).

### Transactional email (Postbox)

`infrastructure/email.py:send_email` uses the existing asynchronous SESv2 SDK.
Templates, notification routing and auth-email tasks keep their current owners.
No UniSender fallback remains. The provider contract is recorded in
`backend/tests/manual/PROVIDER_FACTS.md` (`contract-postbox-email`).

1. In each Postbox identity's folder, create a dedicated service account with
   `postbox.sender` and a **static access key** (not an AI/SMTP API key).
   Keep development and production accounts/credentials separate.
2. Local `.env`: `POSTBOX_ACCESS_KEY` is the static key's `key_id`, not the
   service-account ID or access-key resource ID; `POSTBOX_SECRET_KEY` is its secret.
   Keep `EMAIL_ENABLED=true`. After changing `.env`, recreate the development
   backend and task workers to load the new environment; a restart alone retains
   the container's old environment.
3. Production: add `postboxAccessKey` and `postboxSecretKey` to the existing
   `secrets:` block in GitHub's `prod` Environment `SECRETS_PROD_YAML`, and to the
   protected manual-deploy backup. Remove `unioneApiKey`. Helm refuses to render
   with email enabled and either new credential absent. Do not rotate the
   existing AI or object-storage credentials.
4. `config.postboxEndpoint` / `config.postboxRegion` default to the RU endpoint
   `https://postbox.cloud.yandex.net` / `ru-central1`. The matching application
   settings are `POSTBOX_ENDPOINT` / `POSTBOX_REGION`; other regional deployments
   must explicitly verify their own provider, credentials and data route.
5. Publish both Easy DKIM CNAMEs for each identity at the authoritative DNS
   provider, and verify each identity in Postbox. Leave inbound MX and website
   records alone. Edit a single SPF record, never add a second. Count nested
   includes/redirects before changing SPF: on 2026-09-10, the existing Yandex Mail
   chain plus UniSender plus Postbox needs up to 13 lookups (limit 10), and merely
   removing UniSender still leaves 11. Do not copy an unverified combined SPF;
   a separate transactional sending subdomain avoids that shared lookup budget.
   Replace UniSender's `_dmarc` CNAME with a reviewed TXT policy when retiring
   its reporting; never publish TXT alongside that CNAME.
6. Check quotas before cutover (published defaults: 200 messages/24h, 1/second).
   In the identity's Postbox configuration, enable delivery-status logging and
   monitor failures, bounces, complaints and suppression. Retain minimal metadata,
   not message content; do not enable open/click tracking for auth links.
7. Run `make manual M=check_email ARGS="--to <owned-mailbox>"`, then inspect the
   actual inbox/spam placement, Russian text, sender, Reply-To, and received
   `Authentication-Results` (SPF, aligned DKIM, DMARC). API acceptance alone is
   not delivery. Smoke-test registration verification and password reset after
   the authorized rollout. Request quota increases before expected bursts.

The sender returns `True` only for acceptance with a `MessageId`. Multi-recipient
messages use Bcc to preserve recipient privacy. The SDK makes at most three
attempts per submission with bounded connection/read timeouts; auth tasks can
retry the job separately. Submission is not exactly-once: an ambiguous timeout
can duplicate an email. Do not bulk-replay old auth emails with expired tokens;
users request fresh recovery links. Acceptance/rejection logs omit subjects,
bodies and raw provider error messages. An unverified domain, paused account or
missing credentials is a failed submission, never success.

### Telegram notifications

Configure `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_USERNAME` and `TELEGRAM_WEBHOOK_SECRET`
through the existing secret/config values. Use separate bots per environment;
one bot can have only one webhook. Do not register it from pod startup.
Provider contract: [Telegram setWebhook / getWebhookInfo](https://core.telegram.org/bots/api#setwebhook).

From an authorized environment with those credentials loaded:

```sh
uv run --directory backend python -m scripts.configure_telegram --base-url https://alloya.ru
uv run --directory backend python -m scripts.configure_telegram --base-url https://alloya.ru --apply
```

The first command is read-only; the second registers the authenticated endpoint after
checking the bot identity and unsigned/signed no-op requests. It refuses to
replace another URL and preserves pending updates. Never copy a token into a
command-line URL, log or support ticket.

After registration, create a fresh connection in notification settings and press
Start in the private bot chat. Check the active binding and then a real notification
sent by the production worker. Check `getWebhookInfo` for pending updates/errors.
API acceptance is not device receipt; an active binding proves only enrollment.
Test outbound HTTPS to `api.telegram.org:443` from backend and worker, not only a
laptop. If connections time out before TLS, resolve cluster/provider egress;
do not compensate with longer enrollment TTLs or an unapproved public proxy.

When the production network cannot reach Telegram reliably, set
`secrets.telegramProxyUrl` (`TELEGRAM_PROXY_URL`) to an operator-controlled
HTTP(S) CONNECT proxy. Empty means direct; the Telegram client ignores ambient
`HTTP_PROXY`/`HTTPS_PROXY` settings. This setting applies to the bot client only,
including the provisioning script, not to voice providers or incoming webhooks.
No additional Python dependency or Bot API server is needed.

The proxy must authenticate clients, allow only `CONNECT api.telegram.org:443`
and deny other destinations. Use HTTPS for a publicly reachable proxy; plaintext
HTTP is appropriate only inside a protected private network/tunnel. Keep Telegram
certificate verification enabled and do not terminate its TLS on the relay.
Do not put bot credentials on that host or retain notification payloads there.
Review the location/data flow before enabling a foreign route: encrypted transit
does not establish compliance of the existing Telegram notification payloads.

Verify the route from both production backend and worker: `getMe`, webhook status,
then one synthetic notification to the operator's enrolled chat and confirmation
of receipt. Also verify bad proxy credentials and a forbidden destination fail
closed. No automatic direct fallback or message retry is added; a timeout after
submission cannot safely establish that Telegram did not deliver the message.
Activation requires the client release as well as the secret; changing the secret
alone does not add proxy support to older images. Keep the setting in the GitHub
production values so the next Helm release does not silently remove it.

### Adding a new secret field

1. Add the key to `secrets-prod.example.yaml` (and your real `secrets-prod.yaml`).
2. Add a placeholder `--set secrets.<key>=...` to `helm_args_local` in the
   Makefile so local smoke tests render.
3. Add a matching `required(...)` line to `templates/backend/secret.yaml` so
   deploys fail loud if a value is missing.
4. Add the key to `values.yaml`'s `secrets:` block with an empty default.
5. For CI, add the key to the `SECRETS_PROD_YAML` GitHub Secret (the whole `secrets:` block).

### Secret-shape convention

All 32-byte symmetric keys (AES-256-GCM/session) are stored as
**urlsafe base64 without `=` padding** — the 43-char form
`secrets.token_urlsafe(32)` emits. Keeps Makefile `--set` arguments free
of the `=` that collides with helm's `key=value` separator. The backend's
`integrations/crypto._aes_key` re-pads on load, so padded
keys also work — rotation between forms is safe. Generate new keys
unpadded to keep the convention clean.

## Local smoke test (Docker Desktop Kubernetes)

```bash
make k8s-prereqs   # one-time per machine: install Traefik
make k8s-up        # build, load images, install chart
# open http://alloya.local/
make k8s-down      # uninstall + delete namespace
```

`make k8s-up` does three things:

1. Builds `alloya-backend:$SHA` and `alloya-frontend:$SHA` (same git
   short-SHA tagging CI uses).
2. Loads both images into the kind containerd via
   `docker exec ... ctr images import`. Docker Desktop's k8s is
   kind-based; without this step kubelet returns `ErrImageNeverPull`.
3. Runs `helm upgrade --install` with `values.yaml` plus all local
   overrides inline as `--set` flags. Provider keys (Yandex, Exolve,
   payment providers, …) are placeholders so the chart renders; features that
   need them stay off until you `make k8s-up` with real values from your
   shell environment.

## Cluster prerequisites (prod, one-time)

Installed **once per cluster**, separate from the app release — different
lifecycle, so they don't belong in the chart. No secrets here — the image-pull
secret is auto-provisioned by Timeweb (see step 5). metrics-server (for HPA) ships with Timeweb clusters, so it's not listed here.

**1. Traefik** — ingress + TLS termination. The `LoadBalancer` Service makes
Timeweb auto-provision a balancer (shows as "K8S" in the console, ~10 min); its
external IP is the single DNS target.

```bash
helm repo add traefik https://traefik.github.io/charts && helm repo update
helm upgrade --install traefik traefik/traefik \
  --version 40.2.0 --namespace traefik --create-namespace \
  -f helm/values-traefik.yaml
kubectl -n traefik get svc traefik -w   # wait for EXTERNAL-IP
```

**2. DNS + firewall** — point `alloya.ru` and `www.alloya.ru` A records at that
EXTERNAL-IP, and open inbound 80/443 to the cluster in Timeweb Cloud Firewall.

**3. cert-manager** — issues/auto-renews the TLS cert into the Secret the
IngressRoute reads (the `Certificate` itself is part of the chart).

```bash
helm upgrade --install cert-manager oci://quay.io/jetstack/charts/cert-manager \
  --version v1.20.2 --namespace cert-manager --create-namespace \
  --set crds.enabled=true
```

**4. ClusterIssuers** — Let's Encrypt via HTTP-01 through Traefik. Use
`letsencrypt-staging` for the first run (LE prod has tight rate limits), then
switch to prod.

```bash
kubectl apply -f - <<'EOF'
apiVersion: cert-manager.io/v1
kind: ClusterIssuer
metadata:
  name: letsencrypt-staging
spec:
  acme:
    server: https://acme-staging-v02.api.letsencrypt.org/directory
    email: ops@example.com
    privateKeySecretRef:
      name: letsencrypt-staging-account-key
    solvers:
      - http01:
          ingress:
            ingressClassName: traefik
---
apiVersion: cert-manager.io/v1
kind: ClusterIssuer
metadata:
  name: letsencrypt-prod
spec:
  acme:
    server: https://acme-v02.api.letsencrypt.org/directory
    email: ops@example.com
    privateKeySecretRef:
      name: letsencrypt-prod-account-key
    solvers:
      - http01:
          ingress:
            ingressClassName: traefik
EOF
```

`values-prod.yaml` defaults to `letsencrypt-prod`; for the dry-run add
`--set certManager.clusterIssuer=letsencrypt-staging` to the deploy, confirm a
cert issues (it'll be untrusted — that's expected for staging), then redeploy
without the override for a real cert.

**5. Image-pull secret** — the private **Timeweb Container Registry**
(`432ee26e-alloya.registry.twcstorage.ru`). Connect the registry to the
`alloya-prod` namespace in the Timeweb panel; this **auto-provisions** the pull
secret (`craas-432ee26e-alloya`) — no manual `kubectl create secret` needed.

```bash
kubectl create namespace alloya-prod
```

## Deploying

On first install, Helm creates the Alembic Job alongside its database and configuration and waits for both migration completion and workload readiness. On upgrade, the pre-upgrade Job completes before Helm updates workloads. The first successful upgrade removes the completed install Job.

### Manual (laptop, prod)

```bash
helm upgrade --install alloya ./helm \
  -n alloya-prod --create-namespace \
  -f helm/values.yaml \
  -f helm/values-prod.yaml \
  -f helm/secrets-prod.yaml \
  --wait=watcher --wait-for-jobs --timeout 10m
```

### CI (GitHub Actions)

`.github/workflows/ci.yml` runs **lint + test on pushes to `main` and on PRs**.
A release tag (`refs/tags/v*`) **skips lint + test** and runs build + deploy only so **tag a green `main`** — that commit was already validated there, and the tag's build job still compiles both images, so build breaks are still caught. The build + deploy jobs build/push images and `helm upgrade` to prod, with the `secrets:` block `-f`ed from the `prod` Environment (`SECRETS_PROD_YAML`) — no secrets file in the repo. They require the cluster + GitHub `prod` Environment secrets to exist.

### CI secrets (GitHub `prod` Environment)

| Secret | Purpose |
| --- | --- |
| `KUBECONFIG_FILE` | **base64-encoded** kubeconfig for the prod cluster (`base64 < kubeconfig \| pbcopy`). The deploy job `base64 -d`s it. |
| `SECRETS_PROD_YAML` | The whole `secrets:` block (from secrets-prod.example.yaml), written to a temp file and `-f`-ed into helm at deploy. |

## Draining a pod

`preStop` calls `/health/drain` with the token the pod issued at startup (`handlers/drain_token.py`);
without it the route is a 404, so no proxy header or peer address can drain a pod. `forwardedAllowIPs` is documented beside its value.

## LiveTTS voice cutover

Revision `a6b3d8f91e20` converts active assistant voices and scheduled/queued/processing
call configurations to the separate LiveTTS family. Completed/failed call
profiles and historical prices are unchanged. Several old voices map to one
new voice, so downgrade cannot recover the original selection.

This is not a rolling-compatible data change: old pods cannot read the new
amplua values, while new pods cannot serve retired voices. Do not run the
pre-upgrade migration while old backends or workers can admit calls or mutate
assistants. Stage tested images first; capture the existing configuration and
pending call snapshots in an access-controlled RU backup. Pause admission and
dial producers, drain live calls, and suspend autoscaling before stopping the
old application pods. Run the migration and replace backend, workers,
dispatcher and frontend together, then restore their recorded replica counts,
autoscaling and admission. Keep the database, storage and carrier services up.

Verify the six-voice catalog, role compatibility, a native reply, injected
speech, interruptions, team handoff, billing metering and a controlled owned
PSTN call before closing the maintenance window. If rollback is necessary,
stop new admission and drain again, then restore the saved active voice
configuration and migration revision together with the old images. New
assistants or pending calls created after cutover need explicit reconciliation;
never claim a blind `helm rollback` reverses this migration. Production audio
and configuration backups stay in RU.

## Conversation engine cutover

The native runtime and answer model belong to the application release; there is
no chart-level or application engine override. The first STS-to-native release
needs a coordinated replacement of all application processes. A release tag
deploys automatically and does not enforce this maintenance procedure: do not
push its production tag before admission/producers are paused and old pods drained.
Candidate gate results and the unavailable physical-PSTN check must be recorded
explicitly; local SIP is not a substitute for that missing evidence.

1. Stage qualified images and retain the preceding Git baseline and evaluation
   artifacts. Back up the release, configuration, replica/autoscaling settings
   and pending call profiles in access-controlled RU storage.
2. Pause admission and dial producers, including the scheduler; suspend
   autoscaling, drain owned `CallSession` rows and LiveKit rooms, then stop the
   application pods. Keep the database, storage and carrier edge running.
3. Use the manual deployment above with the same qualified release for every
   backend, worker and scheduler. Remove obsolete engine/model environment keys
   from private release settings rather than treating them as switches. Media
   admission reassembles the platform prompt from each frozen
   customer profile and persists it with the winning session
   claim; do not bulk replace queued profiles with current assistant edits.
4. Verify every process's configuration, a queued pre-cutover call, speech,
   interruptions, handoff, action receipts and cost records, including an owned
   physical PSTN destination. Restore replicas, autoscaling and admission only
   after these checks pass. If owned physical PSTN is unavailable, retain the
   explicit gap; do not label the release fully PSTN-qualified.

Rollback requires the same pause and drain, then matching images and configuration.
Historical call profiles and costs stay unchanged; old images may not understand
new data. The LiveTTS migration above has separate data rollback requirements.
The retired runtime remains reproducible from Git baseline `8e588595` and retained
evaluation evidence, not as a permanently selectable serving path.

## Billing credit cutover

Revision `c2f7a9d41e60` is additive, but old code ignores funded allowance
credit. The first credit-aware release requires this one-time maintenance
procedure **before migration**. Tag-triggered deployment does not enforce it;
do not push the production tag before step 1 is complete.

1. Save the release, configuration and replica/autoscaling settings. Pause
   admission and financial producers, stop the scheduler, suspend autoscaling,
   and drain backend calls and worker operations before scaling them to zero.
   Verify no old billing process remains or can restart; retain queued jobs and
   reconcile in-flight payments using the existing [billing checkpoints](../backend/BILLING.md#financial-deletion-and-release-cutover).
2. Deploy the matching qualified backend/worker/scheduler release and migration.
   Keep the database, storage and carrier services running. Preserve captured
   payment/call terms; do not rewrite queued jobs.
3. Verify the new images, explicitly restore saved nonzero replica counts, and
   check readiness, allowance/settlement and autoscaling before reopening
   admission. A positive HPA minimum does not restart a Deployment scaled to zero.

CI serializes production deployments without cancelling an active one. The
maintenance procedure remains manual; no cluster-inspection framework is added.

## Rolling back

**Do not roll back across the credit boundary with nonzero credit.** Use a forward
repair; never erase funded allowance to enable rollback. Even with zero credit,
drain again and review schema/code compatibility together, following
[billing](../backend/BILLING.md). The commands below require a compatible revision.

Helm-level rollback (rolls chart values too):

```bash
helm history alloya -n alloya-prod                # list revisions
helm rollback alloya 12 -n alloya-prod --wait=watcher --wait-for-jobs
```

> Rollback restores the chart and image against the current database schema.
> Rolling back to the initial revision also recreates its ordinary install Job,
> which runs that image's `alembic upgrade head`. Verify the image recognizes
> the deployed Alembic revision and can serve the current data before rollback.

> ⚠️ Past a database migration this is unsafe — rolling back to a pre-`alembic upgrade` image runs old code against the new schema. Roll *forward* with a fix instead.

Identifying what to roll back to — CI deploys the release tag as the image tag
(`--set backend.image.tag=<vX.Y.Z>` in `.github/workflows/ci.yml`), so read it off
the Deployment:

```bash
kubectl -n alloya-prod get deployment alloya-backend \
  -o jsonpath='{.spec.template.spec.containers[0].image}'
# → 432ee26e-alloya.registry.twcstorage.ru/alloya/backend:v1.4.2
git show v1.4.2
```

kubectl-level rollback (just the Deployment, no chart values):

```bash
kubectl -n alloya-prod rollout undo deployment/alloya-backend \
  --to-revision=7
```

## Verifying a deploy

```bash
# What will actually be applied:
helm template alloya ./helm \
  -f helm/values.yaml -f helm/values-prod.yaml -f helm/secrets-prod.yaml \
  | less

# Pod rolled because the secret changed?
kubectl -n alloya-prod rollout status deployment/alloya-backend

# Which Secret version did the pod land on?
kubectl -n alloya-prod get pod -l app.kubernetes.io/component=backend \
  -o jsonpath='{.items[0].metadata.annotations.checksum/secret}'
```

Deployments carry a `checksum/secret` annotation so pods auto-roll when
the Secret changes — no manual `kubectl rollout restart` needed after a
rotation.

## Future graduations

- **External Secrets Operator + Yandex Lockbox** when compliance audits ask
  about programmatic rotation, least-privilege access, or audit trails. The
  chart's `Secret` template stays; only the source moves from GH Secrets to
  Lockbox.
- **Persistent staging environment** when paid customers need a
  maintenance-windowed release channel, or a second engineer joins. Add
  `values-dev.yaml` + a `secrets-dev` GitHub Environment + a `deploy:dev` CI
  job and a promotion flow.
