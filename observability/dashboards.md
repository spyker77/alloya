# OpenObserve — starter dashboards & alerts (voice)

Queries for the panels and alerts to set up in OpenObserve. They use **PromQL**
(OpenObserve → metrics). Thresholds marked `TUNE` are placeholders — set them to your SLO.

## 0. First: confirm the metric names

OpenObserve → **Streams** (type `metrics`). From the code the instruments are
(meter `alloya.voice`, histograms, unit `ms`):

| Instrument | Meaning |
| --- | --- |
| `voice.turn.inference` | Server-observed speech stop to the first audio classified as an answer. Includes any recognition, retrieval, generation and synthesis still on the critical path. |
| `voice.turn.felt` | The same interval plus the configured VAD silence window. |
| `voice.turn.first_audio` | Speech stop to the first audio of any source, including filler. |

These histograms cover turns that reached answer audio. An unanswered turn contributes no sample. To measure when the caller hears a price or condition, use word timing on the receiver recording.

Histograms ingested via OTLP become three streams each — `_bucket`, `_sum`, `_count` —
with `.` → `_`. So expect `voice_turn_felt_bucket` etc. **OpenObserve may append the
unit** (`_milliseconds`) — check Streams and adjust the names below if so. The FastAPI
auto-instrumentation also emits an HTTP server-duration histogram (name is
`http_server_duration` or `http_server_request_duration` depending on semconv — confirm).

---

## 1. Dashboard: "Voice Pipeline"

**Turn latency — pipeline (the SLO panel)** — p50/p95/p99, one query each:

```promql
histogram_quantile(0.50, sum(rate(voice_turn_felt_bucket[5m])) by (le))
histogram_quantile(0.95, sum(rate(voice_turn_felt_bucket[5m])) by (le))
histogram_quantile(0.99, sum(rate(voice_turn_felt_bucket[5m])) by (le))
```

**Time to answer audio** — p50/p95:

```promql
histogram_quantile(0.50, sum(rate(voice_turn_inference_bucket[5m])) by (le))
histogram_quantile(0.95, sum(rate(voice_turn_inference_bucket[5m])) by (le))
```

**Answered turn volume** (turns/min):

```promql
sum(rate(voice_turn_inference_count[5m])) * 60
```

**Mean turn latency** (sanity vs percentiles):

```promql
sum(rate(voice_turn_felt_sum[5m])) / sum(rate(voice_turn_felt_count[5m]))
```

**HTTP request rate** + **5xx error ratio** (API health):

```promql
sum(rate(http_server_duration_count[5m]))
sum(rate(http_server_duration_count{http_status_code=~"5.."}[5m])) / sum(rate(http_server_duration_count[5m]))
```

**HTTP latency p95**:

```promql
histogram_quantile(0.95, sum(rate(http_server_duration_bucket[5m])) by (le))
```

---

## 2. Alerts

Create under OpenObserve → **Alerts** (scheduled, evaluate every 1m). Route to Telegram/email.

**A. Estimated answer wait** — p95 exceeds the chosen threshold:

```promql
histogram_quantile(0.95, sum(rate(voice_turn_felt_bucket[5m])) by (le))
```

Fire when `> 2000` ms `TUNE` for 10m. This is your core UX alert.

**B. Slow answer audio** — inspect the generation, synthesis and delivery timestamps to locate the delay:

```promql
histogram_quantile(0.95, sum(rate(voice_turn_inference_bucket[5m])) by (le))
```

Fire when `> 1500` ms `TUNE` for 10m.

**C. HTTP 5xx error-rate spike**:

```promql
sum(rate(http_server_duration_count{http_status_code=~"5.."}[5m])) / sum(rate(http_server_duration_count[5m]))
```

Fire when `> 0.05` (5%) `TUNE` for 5m.

**D. Low HTTP traffic** — use during periods when requests are expected:

```promql
sum(rate(http_server_duration_count[5m]))
```

Fire when `< 0.01` requests/s for 15m. A healthy idle instance can meet this threshold. If the metric disappears entirely, the expression can return no series. Verify the alert's no-data behavior before relying on it for outage detection.

---

## 3. Importable artifacts

- Dashboard: [`dashboards/voice-pipeline.json`](./dashboards/voice-pipeline.json) — built +
  validated (v8 schema, 7 panels). Apply per [`README.md`](./README.md).
- Alerts: **deferred** — §2 above is the spec; build against the v2 alert API once the
  `voice_turn_*` streams exist (after first calls).

## Notes

- `voice.turn.*` only populate **during calls** — make a test call to see them move.
- All windows are `5m`; widen to `15m` for low call volume to smooth the percentiles.
- Tune A/B thresholds from your real p95 once you have a day of call data.
