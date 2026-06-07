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

## Wire the app — the keystone (lights up the dormant OTel)

OpenObserve requires Basic auth on OTLP. Compute it once:

```bash
echo -n '<root-email>:<root-password>' | base64   # → <B64>
```

Then in the app's Helm config:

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

The backend's OTLP/HTTP exporter reads `OTEL_EXPORTER_OTLP_HEADERS` from the env
automatically (no code change). This needs `OTEL_EXPORTER_OTLP_HEADERS` plumbed into the
backend Secret template — ask to apply that small Helm change.

Redeploy the app → traces + the `voice.turn.*` metrics flow into OpenObserve.

## Notes

- The 10 GiB PVC is WAL/cache only; the data lives on S3.
- Single-node (`ZO_LOCAL_MODE=true`) handles >2 TB/day per the docs — ample headroom.
- To reach the dashboard without kubectl later, add a dedicated `observe.alloya.ru`
  Traefik route (TLS + IP allowlist); it serves its own UI/CSP, so it won't touch the
  app's CSP.
