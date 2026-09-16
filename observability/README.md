# Observability (OpenObserve)

Self-hosted OpenObserve — single-node, S3-backed — for logs/metrics/traces. In-region
(152-ФЗ), isolated on a dedicated node, and decoupled from the app's Helm release
(its own namespace + lifecycle).

## Prerequisites

1. **Dedicated node group** (Timeweb) with:
   - label: `pool=observability`
   - taint: `dedicated=observability:NoSchedule`
   - size: **2 vCPU / 4 GiB** to start (OpenObserve ~1 GiB + system + headroom; bump to
     8 GiB for more query/volume runway; avoid 2 GiB → OOM).
2. **Dedicated S3 bucket** (Timeweb) for telemetry, with access keys. Set an
   **object-lifecycle expiry on the bucket that matches `ZO_COMPACT_DATA_RETENTION_DAYS`**
   so OpenObserve's drop and the bucket agree.

## Configure

- `configmap.yaml`: set `ZO_S3_BUCKET_NAME`, confirm `ZO_S3_REGION_NAME`, and review
  `ZO_COMPACT_DATA_RETENTION_DAYS` (default **90** — the 152-ФЗ retention control;
  overrides OpenObserve's 3650-day/10-year default).
- `cp secret.env.example secret.env` (gitignored) and fill: root email/password
  (UI login **and** OTLP identity) + the S3 access/secret keys.

## Deploy

```bash
kubectl apply -k observability/
kubectl -n observability rollout status deploy/openobserve
```

## Dashboard (no public exposure)

```bash
kubectl -n observability port-forward svc/openobserve 5080:5080
# → http://localhost:5080  (log in with the root creds)
```

Ingest stays internal (ClusterIP) — nothing is published to Traefik/the LB.

## When the export target is unreachable

What the app does: every OTLP batch times out, the exporter retries with backoff and logs one
ERROR per failed batch; nothing is buffered beyond the batch processor's queue and no request is
blocked. Two guards keep that failure from feeding on itself (`logging_config.py:ExcludeTelemetryPlumbingFilter`
keeps the exporter's own records out of the OTLP handler, and `sentry.py:init_sentry` ignores the
`opentelemetry.*` loggers so exporter failures never become Sentry events). The pod logs still carry
the errors: that is the outage signal.

What to check, in order:

```bash
kubectl -n observability get deploy,pods,endpoints
kubectl -n observability describe pod -l app.kubernetes.io/name=openobserve | tail -20
kubectl get nodes -L pool
```

`endpoints/openobserve <none>` means no pod is serving. A pod stuck in `Pending` with
`didn't match Pod's node affinity/selector` means no node carries `pool=observability` any more:
the dedicated node group was replaced (a provider upgrade or node rotation recreates nodes without
the group's label and taint). Restore the label and taint on the replacement node in the Timeweb
panel, or label a node by hand as a stop-gap; the pod schedules within a minute and the exporters
recover on their next batch. The store is a `hostPath` under `/var/lib/openobserve` on that node,
so a replaced node starts with an empty local metadata store while the data files stay in S3.

## Wire the app

The app is auto-instrumented (`opentelemetry-instrument`) and exports **metrics + logs**
over OTLP/HTTP (traces are off — `OTEL_TRACES_EXPORTER=none`). OpenObserve requires Basic
auth on OTLP — compute it once:

```bash
echo -n '<svc-account-email>:<token>' | base64   # → <B64>
```

Only two values to set (the rest of the `OTEL_*` config and the Secret plumbing are
already in the chart):

- `helm/values-prod.yaml`:

  ```yaml
  config:
    otelExporterOtlpEndpoint: "http://openobserve.observability.svc.cluster.local:5080/api/default"
  ```

- `helm/secrets-prod.yaml`:

  ```yaml
  secrets:
    otelExporterOtlpHeaders: "Authorization=Basic <B64>"
  ```

Redeploy → `http_server_*`, `db_client_*`, and `voice.turn.*` metrics flow into
OpenObserve.

## Dashboard as code

Validated against OpenObserve **v0.90.3** (org `default`). Queries: [`dashboards.md`](./dashboards.md).

- `dashboards/voice-pipeline.json` — dashboard **v8** schema, 7 panels, PromQL/metrics.

Apply (only host + auth header differ in prod — a service-account `Bearer <token>`
instead of `Basic <b64>`):

```sh
OO=http://localhost:5080; ORG=default; AUTH='Authorization: Basic <b64(user:pass)>'
curl -X POST -H "$AUTH" -H 'Content-Type: application/json' \
  "$OO/api/$ORG/dashboards?folder=default" --data-binary @dashboards/voice-pipeline.json
```

Re-POSTing with empty `dashboardId` creates a new copy; use PUT to update in place.
`voice_turn_*` stream names are unconfirmed until calls populate them — OpenObserve may
append a `_milliseconds` unit suffix; verify in **Streams** and adjust if so.

**Alerts deferred** to reduce surface area. Sentry covers error alerting; voice-latency
alerts need the `voice_turn_*` streams (after first calls). Queries/thresholds live in
[`dashboards.md`](./dashboards.md) §2 — when ready, note the **v2** alert API
(`POST /api/v2/{org}/alerts`) needs a destination + template.

## Notes

- WAL/cache lives on the node: the pod mounts `hostPath /var/lib/openobserve`, not a PVC (the cluster
  has no StorageClass). The data lives on S3; a replaced node starts with an empty local metadata store.
- Single-node (`ZO_LOCAL_MODE=true`) handles >2 TB/day per the docs — ample headroom.
- To reach the dashboard without kubectl later, add a dedicated `observe.alloya.ru`
  Traefik route (TLS + IP allowlist); it serves its own UI/CSP, so it won't touch the
  app's CSP.
