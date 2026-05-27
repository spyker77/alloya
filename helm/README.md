# Alloya Helm chart

Single chart deploying `backend` + `frontend` + `taskiq-worker` + `taskiq-scheduler`.
Infra (Postgres / Valkey / MinIO) runs in-cluster for local smoke tests
and points at managed services (Yandex Cloud) in prod. Knowledge-base
retrieval uses Yandex AI Studio Vector Store directly.

## Layout

```bash
helm/
├── Chart.yaml
├── values.yaml          # chart defaults, non-secret
├── values-prod.yaml     # prod overrides (managed infra, ingress, HPA)
├── secrets-prod.yaml    # SOPS-encrypted prod credentials
└── templates/
    ├── backend/         # Deployment + Service + Secret + HPA + migrate Job
    ├── frontend/        # Deployment + Service + HPA
    ├── taskiq/          # worker + scheduler Deployments + HPA
    ├── postgres/        # StatefulSet (in-cluster only)
    ├── valkey/          # StatefulSet (in-cluster only)
    ├── minio/           # StatefulSet + bucket-init Job
    └── ingress/         # Traefik IngressRoute
```

Local k8s reuses `values.yaml` plus `--set` overrides from the Makefile —
all local knobs (shape, infra toggles, placeholder credentials) live in
one variable (`helm_args_local`) so there's a single place to grep.

## Prerequisites

```bash
brew install sops age helm        # macOS
helm plugin install https://github.com/jkroepke/helm-secrets
```

## First-time setup (TL;DR)

1. **Generate the prod age keypair** — store the private key in your
   password manager:

   ```bash
   mkdir -p ~/.config/sops/age
   age-keygen -o ~/.config/sops/age/alloya-prod.key
   grep '# public key:' ~/.config/sops/age/alloya-prod.key
   ```

2. **Paste the public key** into `.sops.yaml` (replace the placeholder
   `age1prodplaceholder…`).

3. **Encrypt the prod secrets file**:

   ```bash
   sops -e -i helm/secrets-prod.yaml
   head -1 helm/secrets-prod.yaml    # should show "sops:" or "ENC[..."
   ```

   The pre-commit hook (`sops-encrypted`) blocks committing the plaintext
   placeholder by mistake.

4. **Distribute the private key** to whichever CI runs the deploy
   (GitHub Actions today, Yandex SourceCraft when it goes primary). One
   masked variable: `SOPS_AGE_KEY_PROD`. The encrypted file in git is
   host-agnostic — only the key needs to travel.

## Daily workflow

```bash
sops helm/secrets-prod.yaml       # opens $EDITOR with decrypted content
# edit, save, exit
git commit -am "rotate Yandex prod API key"
```

The file stays encrypted on disk; the diff in git is encrypted ciphertext.

### Adding a new secret field

1. `sops helm/secrets-prod.yaml` — add the new key, save.
2. Add a placeholder `--set secrets.<key>=...` line to `helm_args_local`
   in the Makefile so local smoke tests render.
3. Add a matching `required(...)` line to `templates/backend/secret.yaml`
   so deploys fail loud if a value is missing.
4. Add the key to `values.yaml`'s `secrets:` block with an empty default.

### Rotating recipients

Adding/removing an age public key in `.sops.yaml`:

```bash
sops updatekeys helm/secrets-prod.yaml
git commit -am "grant <name> access to prod secrets"
```

Removed recipients still decrypt git history — rotate the affected
secrets after the recipient change.

### Secret-shape convention

All 32-byte symmetric keys (Fernet/AES-GCM/session) are stored as
**urlsafe base64 without `=` padding** — the 43-char form
`secrets.token_urlsafe(32)` emits. Keeps Makefile `--set` arguments free
of the `=` that collides with helm's `key=value` separator. The backend's
`integrations/crypto._normalize_fernet_key` re-pads on load, so padded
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
   overrides inline as `--set` flags. Provider keys (Yandex, Voximplant,
   Twilio, payment providers, …) are placeholders so the chart renders; features that
   need them stay off until you `make k8s-up` with real values from your
   shell environment.

## Deploying

### Manual (laptop, prod)

```bash
helm secrets upgrade --install alloya ./helm \
  -n alloya-prod --create-namespace \
  -f helm/values.yaml \
  -f helm/values-prod.yaml \
  -f helm/secrets-prod.yaml
```

The `helm secrets` plugin decrypts the SOPS file in-memory before passing
it to Helm. Plaintext never touches disk.

### CI (GitHub Actions)

`.github/workflows/ci.yml` runs lint and test on every push; the deploy
job (currently commented out — see `# deploy-prod:` block) follows the
same `helm secrets upgrade` invocation, with `SOPS_AGE_KEY_PROD` and
`KUBECONFIG_FILE` injected from repo secrets. Un-comment the block to
enable auto-deploy from `main`.

### CI variables

| Variable | Purpose |
|---|---|
| `SOPS_AGE_KEY_PROD` | Contents of `~/.config/sops/age/alloya-prod.key`. The single secret needed regardless of which CI host runs the deploy. |
| `KUBECONFIG_FILE` | kubeconfig for the prod cluster. |

When the primary git host moves from GitHub to SourceCraft, only these
two variables need re-vaulting on the new CI side. The encrypted
`secrets-prod.yaml` travels with the repo.

## Rolling back

Helm-level rollback (rolls chart values too):

```bash
helm history alloya -n alloya-prod                # list revisions
helm rollback alloya 12 -n alloya-prod --wait     # roll to revision 12
```

Identifying what to roll back to — every deploy stamps the Deployment
with the commit SHA:

```bash
kubectl -n alloya-prod describe deployment alloya-backend \
  | grep alloya.dev/commit
# → alloya.dev/commit: a3f9c2d1...
git show a3f9c2d1
```

kubectl-level rollback (just the Deployment, no chart values):

```bash
kubectl -n alloya-prod rollout undo deployment/alloya-backend \
  --to-revision=7
```

## Verifying a deploy

```bash
# What will actually be applied:
helm secrets template alloya ./helm \
  -f helm/values.yaml -f helm/values-prod.yaml -f helm/secrets-prod.yaml \
  | less

# Pod rolled because the secret changed?
kubectl -n alloya-prod rollout status deployment/alloya-backend

# Which Secret version did the pod land on?
kubectl -n alloya-prod get pod -l app=alloya-backend \
  -o jsonpath='{.items[0].metadata.annotations.checksum/secret}'
```

Deployments carry a `checksum/secret` annotation so pods auto-roll when
the Secret changes — no manual `kubectl rollout restart` needed after a
rotation.

## Disaster recovery

If the prod age private key is lost: the encrypted `secrets-prod.yaml`
is unrecoverable. Recovery requires re-issuing every external API key
(Yandex, Voximplant, Twilio, payment provider, …), regenerating internal
secrets, generating a new age keypair, and re-encrypting from scratch.

Keep the age private key in **two places**: a hardware-backed keychain
(Secure Enclave / YubiKey) and a break-glass copy in a password manager
behind MFA. CI gets a copy in its secret vault. That's three independent
copies — enough that any single loss is recoverable.

## Future graduations

- **External Secrets Operator + Yandex Lockbox** when compliance audits
  ask about programmatic rotation, least-privilege access, or audit
  trails of who decrypted when. The chart's `Secret` template stays;
  only the source changes.
- **Persistent staging environment** when paid customers need a
  maintenance-windowed release channel, or a second engineer joins and
  needs a shared non-local environment. Add `values-dev.yaml` +
  `secrets-dev.yaml` (re-introduce the `.sops.yaml` rule), a `deploy:dev`
  CI job, and a promotion flow.
