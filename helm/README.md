# Alloya Helm chart

Single chart deploying `backend` + `frontend` + `taskiq-worker` + `taskiq-scheduler`.
Infra (Postgres / Valkey / MinIO / Qdrant) runs in-cluster for local smoke tests
and points at managed services (Yandex Cloud, VK Cloud) for prod.

## Gitflow & deploy policy (one paragraph)

Trunk-based. `main` is the only long-lived branch. Every merge to `main`
auto-deploys to prod — no click-gate, no staging hop. Rollback via
`helm rollback` using the commit SHA stamped on each Deployment. Image
identity is the git short-SHA (`$CI_COMMIT_SHORT_SHA`); registry tag
immutability is enforced at the GitLab side so a tag can be pushed exactly
once. No semantic versioning, no release branches — revisit only when the
team grows past one engineer or a paying customer needs a maintenance
window.

## Layout

```bash
helm/
├── Chart.yaml
├── values.yaml          # chart defaults, non-secret
├── values-prod.yaml     # prod overrides (managed infra, ingress, HPA…)
├── secrets-prod.yaml    # SOPS-encrypted prod credentials (only cloud env)
└── templates/
    ├── backend/         # Deployment + Service + Secret + HPA + migrate Job
    ├── frontend/        # Deployment + Service + HPA
    ├── taskiq/          # worker + scheduler Deployments + HPA
    ├── postgres/        # StatefulSet + Service + Secret (in-cluster only)
    ├── valkey/          # StatefulSet + Service (in-cluster only)
    ├── minio/           # StatefulSet + Service + bucket-init Job
    ├── qdrant/          # StatefulSet + Service (in-cluster only)
    └── ingress/         # Traefik IngressRoute (all environments)
```

One values file (`values-prod.yaml`) for cloud. One encrypted secrets
file (`secrets-prod.yaml`) for cloud. Local Docker Desktop k8s reuses
`values.yaml` plus `--set` overrides from the Makefile — *all* local
knobs (shape, infra toggles, placeholder credentials) live in one
variable (`helm_args_local`) so there's a single place to grep.

### Secret-shape convention

All 32-byte symmetric keys (Fernet/AES-GCM/session keys) are stored as
**urlsafe base64 without `=` padding** — the 43-character form that
`secrets.token_urlsafe(32)` emits in Python. This keeps:

- Local placeholder values in the Makefile's `--set` arguments free of
  the `=` character that would otherwise collide with helm's `key=value`
  separator.
- Prod values in `secrets-prod.yaml` grep-friendly and copy-pasteable.
- The shape of every 32-byte key in the repo identical regardless of
  environment.

The backend's `src/integrations/crypto.py::_normalize_fernet_key` re-pads
on load, so a traditionally padded key (44 chars ending in `=`) also
still works — rotation from one form to the other is safe. Keep the
no-padding form when generating new keys so the convention stays clean.

## Local smoke test (Docker Desktop Kubernetes)

```bash
make k8s-prereqs   # one-time per machine: install Traefik + hosts-file hint
make k8s-up        # build, load into kind containerd, install chart
# open http://alloya.local/
make k8s-down      # uninstall + delete namespace
```

`make k8s-up` does three things:

1. **Builds** `alloya-backend:$SHA` and `alloya-frontend:$SHA` — the same
   short-git-SHA tagging CI uses, so `pullPolicy: IfNotPresent` finds every
   new build without the `pullPolicy: Never` + `docker rmi` footgun.
2. **Loads** both images into the `desktop-control-plane` container's
   containerd. Docker Desktop's k8s is kind-based, so host images aren't
   visible to kubelet by default (`ErrImageNeverPull`).
3. **Installs** the chart via `helm upgrade --install` with `values.yaml`
   plus every local override (image source, hostname, TLS off, in-cluster
   infra toggles, *and* placeholder credentials) expressed inline as
   `--set` in `helm_args_local`. No companion `values-local.yaml` or
   `secrets-local.yaml` file — one Makefile variable is the whole local
   story.

Provider keys (OpenAI, Yandex, Voximplant, …) in `helm_args_local` are
placeholder strings so the chart renders; features that need them stay
off until you paste real keys into the Makefile *or* your shell
environment and `make k8s-up` with an override.

## One-time setup

### 1. Install tooling

```bash
brew install sops age helm          # macOS
helm plugin install https://github.com/jkroepke/helm-secrets
```

### 2. Generate the prod age keypair

One keypair for prod. Private key never leaves the holder.

```bash
mkdir -p ~/.config/sops/age
age-keygen -o ~/.config/sops/age/alloya-prod.key

# Extract the public key — paste into ../.sops.yaml
grep '# public key:' ~/.config/sops/age/alloya-prod.key
```

Update `.sops.yaml` at repo root with the public key (replace the
placeholder `age1prodplaceholder…` entry).

### 3. Encrypt the secrets file

```bash
# From repo root:
sops -e -i helm/secrets-prod.yaml
```

Now the file is safe to commit. Verify:

```bash
head -5 helm/secrets-prod.yaml          # should show ENC[AES256_GCM...] ciphertext
```

### 4. Distribute keys

- **Prod key** — ops-on-call only. Store on a hardware-backed keyring
  (YubiKey, Secure Enclave) plus one break-glass copy in the password
  manager behind MFA.
- **CI** — add `SOPS_AGE_KEY_PROD` as a masked CI variable. Rotate the
  variable whenever an ops member leaves.

## Daily workflow

### Edit a single secret

```bash
sops helm/secrets-prod.yaml       # opens $EDITOR with decrypted content
# edit, save, exit
git add helm/secrets-prod.yaml
git commit -m "rotate OpenAI prod key"
```

The file stays encrypted on disk; the diff in git is an encrypted blob.

### Add a new secret field

1. Add the plaintext key to `secrets-prod.yaml` (via `sops <file>`, not
   direct edit — the file is encrypted) and add a matching
   `--set secrets.<key>=<placeholder>` line to `helm_args_local` in the
   Makefile so local smoke tests render.
2. Add the matching `required(...)` line to
   `templates/backend/secret.yaml` so deploys fail loud if someone forgets
   a value.
3. Add the key to `values.yaml`'s `secrets:` block with an empty default.

### Rotate a prod key

```bash
sops helm/secrets-prod.yaml       # edit, save
git commit -am "rotate OpenAI prod key"
```

### Re-encrypt after a recipient change

Adding a new age recipient to `.sops.yaml`:

```bash
# After editing .sops.yaml:
sops updatekeys helm/secrets-prod.yaml
git commit -am "grant <name> access to prod secrets"
```

Removing a recipient requires the same `updatekeys` call plus rotation
of all affected secrets — the old key still decrypts the git history.

## Deploying

### Manual (laptop, prod)

```bash
helm secrets upgrade --install alloya ./helm \
  -n alloya-prod --create-namespace \
  -f helm/values.yaml \
  -f helm/values-prod.yaml \
  -f helm/secrets-prod.yaml
```

The `helm secrets` plugin decrypts the SOPS file in-memory before
passing it to Helm. Plaintext never touches disk.

### CI (GitLab)

The full pipeline is in `.gitlab-ci.yml` at the repo root. Stages:

```bash
lint  →  test  →  build  →  deploy
```

- **build:backend / build:frontend** — `docker buildx build --push` to
  `$CI_REGISTRY_IMAGE/backend` and `.../frontend`, tagged with
  `$CI_COMMIT_SHORT_SHA`. Buildx registry cache (`buildcache` tag)
  ping-pongs layers between runs so rebuilds are fast. Runs only on the
  `main` branch — MRs skip the push.
- **deploy:prod** — auto-deploys every green `main` commit. Uses `helm
  secrets upgrade --install`, decrypting `secrets-prod.yaml` via SOPS
  in-memory.

The deploy job annotates both Deployments with the full commit SHA
(`alloya.dev/commit=…`) so `kubectl describe deployment` identifies
exactly what shipped, without leaving kubectl.

#### CI variables to set

In **Settings → CI/CD → Variables** (protected branches):

| Variable | Type | Value |
|---|---|---|
| `SOPS_AGE_KEY_PROD` | masked, protected | contents of `~/.config/sops/age/alloya-prod.key` |
| `KUBECONFIG_FILE` | file, protected, environment-scoped | kubeconfig for the prod cluster |

`CI_REGISTRY_USER` / `CI_REGISTRY_PASSWORD` are provided automatically by
GitLab — no manual setup.

### Registry tag immutability (one-time cluster hardening)

**This is the setting that makes commit-SHA tags as strong as digests.**

GitLab → your project → **Settings → Packages & registries → Container
Registry** → toggle **"Tags are immutable"** to *enabled*.

Once on, a tag can be pushed exactly once. A forced repoint of
`backend:a3f9c2d` → different content becomes impossible at the registry
layer, not the client layer. This closes the only concrete supply-chain
threat digests would have solved — without the `kubectl describe`
readability loss.

We are explicitly **not** using image digests because:

- Private project-scoped registry + single push path (GitLab CI) means
  nobody else can repoint a tag even without immutability — CI is the
  only pusher.
- `kubectl describe pod` showing `backend:a3f9c2d` is immediately
  `git show`-able; `backend@sha256:4f1a…` requires another lookup.
- Revisit this choice when any of: (a) GitOps (ArgoCD/Flux) is adopted,
  (b) a second human gets registry push access, (c) compliance asks about
  SLSA / supply-chain posture.

## Rolling back

Two mechanisms, both work on any release deployed via CI.

### Helm-level rollback (preferred — rolls chart values too)

```bash
helm history alloya -n alloya-prod                # list revisions
helm rollback alloya 12 -n alloya-prod --wait     # roll to revision 12
```

Rolls Deployments, Services, ConfigMaps, Secrets — everything the chart
manages — back to the state of revision 12 in one shot.

### kubectl-level rollback (just the Deployment)

```bash
kubectl -n alloya-prod rollout history deployment/alloya-backend
kubectl -n alloya-prod rollout undo   deployment/alloya-backend \
  --to-revision=7
```

Use this when you want to revert the pod image without reverting a
concurrent config/secret change the chart shipped.

### Identifying what to roll back to

Every deploy stamps the Deployment with the commit SHA as an annotation,
so you can map revisions → git commits without leaving kubectl:

```bash
kubectl -n alloya-prod describe deployment alloya-backend \
  | grep alloya.dev/commit
# → alloya.dev/commit: a3f9c2d1e8f94b5a...
git show a3f9c2d
```

## Verifying a deploy

```bash
# What will actually be applied:
helm secrets template alloya ./helm \
  -f helm/values.yaml \
  -f helm/values-prod.yaml \
  -f helm/secrets-prod.yaml | less

# Pod rolled because the secret changed?
kubectl -n alloya-prod rollout status deployment/alloya-backend

# Which Secret version did the pod land on?
kubectl -n alloya-prod get pod -l app=alloya-backend \
  -o jsonpath='{.items[0].metadata.annotations.checksum/secret}'
```

The Deployments have a `checksum/secret` annotation so pods auto-roll
when the Secret changes — no `kubectl rollout restart` needed after a
rotation.

## When to graduate beyond SOPS

This setup is pragmatic and scales to one or two engineers with shared
rotation responsibility. Consider migrating when:

- You hit a compliance audit that asks about programmatic rotation or
  least-privilege access (SOC 2, ISO 27001) — then swap the `Secret`
  template body for `ExternalSecret` CRDs backed by Vault / Yandex
  Lockbox. The template shape in this chart stays; only the Secret's
  source changes.
- Team grows past 5 engineers and secret-subset access becomes real
  (e.g. QA should see test but not prod keys) — same move.
- You need auto-rotating mounted secrets (e.g. database password rotated
  hourly) — CSI Secret Store Driver.

Until then, SOPS + age + `helm-secrets` is the correct tool.

## When to add a dev/staging environment

Not yet. Local smoke-testing via `make k8s-up` catches chart-render
issues; prod auto-deploy catches integration issues within minutes of
merge. A persistent dev/staging cluster earns its cost only when:

- **Paid customers** need a maintenance-windowed release channel.
- A **second engineer** joins and needs a shared non-local environment
  for in-progress features.
- **Compliance** asks for a gated pre-prod where security tooling runs
  before a change touches customer data.

When one of those triggers, add a `values-dev.yaml` + `secrets-dev.yaml`
pair (re-introduce the `.sops.yaml` rule), a `deploy:dev` CI job, and a
`dev` branch with merge-to-main as the promotion step. The chart
supports it today; the absence is a scope choice, not a missing feature.
