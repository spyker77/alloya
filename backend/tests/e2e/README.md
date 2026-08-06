# Telephony e2e — real-services inbound test

Proves the inbound telephony chain end-to-end against the **real** production services with **test data + one
mock** (Yandex). No PSTN, no Exolve, no human. Run: `make e2e-telephony`.

Everything lives in `backend/tests/e2e/` and is excluded from the default `make backend-test` by the
`pytest.mark.e2e` marker (`-m=not e2e` in `pyproject.toml`) — not by location. The heavy stack is the `e2e`
profile in the root `compose.test.yml`: real `app` (`uvicorn src.main:app`) + real `dispatcher` (the helm
command `uvicorn ...livekit_dispatcher:create_app`) + `livekit-server` + `livekit-sip` + `e2e-migrate` +
`e2e-runner`, on a Docker **bridge** net (stack configs in `stack/`, `use_external_ip: false`). `fake-yandex`
is the only mock, wired in via the `YANDEX_REALTIME_BASE_URL` seam; the media leg uses `ws` via the
`MEDIA_STREAM_SCHEME` seam (default `wss` in prod).

## Runs in the default suite (fast, no Docker)

- **`test_fake_yandex.py`** — verifies `fake_yandex.py` (the offline Yandex realtime stand-in) emits the real
  event shapes and the `GREETING` transcript, and that a scripted tool tape puts a `function_call` item in
  `response.done` and then speaks the turn that follows the app's `function_call_output`.
- The `YANDEX_REALTIME_BASE_URL` seam, covered by `tests/handlers/test_realtime_connect.py`.

## Layer 1 — signalling (`test_inbound_signalling.py`)

Provisions the inbound trunk + trunk-bound `--individual call` dispatch + a loopback outbound trunk (all via the
prod `LiveKitSipTrunkManager` SDK, no `lk` CLI), dials a real INVITE that re-enters as inbound, and asserts a
`call_<number>_*` dispatch room was created. Teeth: a stale/wrong trunk binding (the exact prod drift, see
`project_inbound_dispatch_trunk_drift`) creates zero `call_*` rooms → fail.

## Layer 2 — transcript (`test_inbound_transcript.py`)

The full answer chain: `INVITE → dispatch room → room_started webhook → real dispatcher → bridge →
/api/webhook/call/attach → real process_inbound_call → media-stream WS → fake Yandex greeting → Message row in
DB`. `seed.py` seeds workspace/trial-subscription/assistant(ASSISTANT_SPEAKS_FIRST)/ACTIVE-phone, committing
through `src.infrastructure.db.engine` directly so the rows survive the root conftest's rolled-back
`_override_db` session and are visible to the separate `app` process.

## Layer 3 — writes (`test_inbound_write.py`, `make e2e-write`)

The only e2e that reaches a **customer's external system**. `fake_vendor.py` is a retailCRM: it mints a
self-signed cert at container start, serves `POST /api/v5/orders/create` over **TLS on 443** under the compose
network alias `e2e.retailcrm.ru`, and exposes what it received on a plain-HTTP introspection port (9104) that
the test reads. Nothing in the client is faked or branched — `RetailcrmClient` pins
`https://<subdomain>.retailcrm.ru` and verifies the certificate, so the seam is the **network**: the alias is
that hostname here, and the `app` trusts the cert through `SSL_CERT_FILE` (public bundle **plus** this cert, so
no other https call loses its trust store).

One real inbound call drives `stack/write_tape.json` — the same file `make e2e-write` feeds to `fake-yandex`
and the test unpacks, so the scripted `function_call`s and the expected effects cannot drift. Seven scripted
writes over one call cover: a declared write reaching the vendor with the caller's line injected server-side, an
identical repeat replayed from the ledger instead of rewritten, a value never read back aloud nudged **once**
and then let through, a write the vendor accepts and never answers settling as outcome-unknown and never being
retried, and `MAX_WRITES_PER_CALL` refusing the extra write while the call keeps talking. All five assert on
what the **vendor** received and what the caller was told — never on internal call counts.

## Complementary: 2-DID prod canary (not in this dir)

Local e2e proves *our wiring*, not that Exolve routes the DID. `check_telephony_qa.py` codes the AI-to-AI form —
point `CALLER_ID`/`DEST_NUMBER` at **two** owned DIDs (sidesteps the Exolve 400 on a single-DID self-call), run
`--scenarios happy_path` on demand against prod after a telephony change, alert on failure — never on a schedule (it dials a real DID and drives a real model).
