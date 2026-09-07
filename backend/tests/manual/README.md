# Manual harnesses

`make e2e-identity` exercises logged-out, existing-account, already-member,
expired-invite, and zero-membership onboarding in a real browser against the
local stack. It uses deterministic temporary users, cleans them on exit, spends
no provider credits, and intentionally stays outside `make all`/CI.

Run-on-demand checks against **real** services — the real model, the real telephony leg, the
real dev stack. None of them run in CI: they cost money or need a stack that CI does not have.

```bash
make manual M=<harness> [ARGS="..."]
```

`make manual` with no `M` prints a pointer back here. Output is unbuffered, so long runs stream.

`make vitals` bundles the cheap always-relevant subset — extractor probe, classifier floors at
`--repeats 1`, and two live data-capture calls — into one scorecard run (~1$, dev stack + OPENAI key).
Run it after any prompt/control-plane change and before a prod push; it is an instrument, not a CI gate.
`CALLER=gemini` swaps the data-capture caller when OpenAI credits are dry. The compose backend does NOT
hot-reload: `docker compose restart backend` before any live run, or you measure stale code.

## Harnesses

Harnesses that touch the DB from the host (KB attach checks, anything importing `tests._kb`) need
`DATABASE_URL` pointing at `localhost` — the repo-root `.env` aims at the docker-internal hostname `db`,
which only resolves inside compose. One-liner: `export DATABASE_URL="$(grep -h '^DATABASE_URL' .env | cut -d= -f2- | sed 's|@db:|@localhost:|')"`.

| `M=` | What it answers | Costs / needs |
| --- | --- | --- |
| `check_realtime_conformance` | Do the Yandex realtime protocol assumptions the handlers depend on still hold (barge-in truncate, no audio after `end_call`, tool-result ordering)? | real model — `YANDEX_API_KEY`, `YANDEX_FOLDER_ID` |
| `check_control_conformance` | Does the control-plane classifier still route / END / ESCALATE accurately, per category floor? | real model — same keys |
| `check_write_chain` | Does the real in-call model finish a lookup→write chain, and refuse to write a slot it was just told is taken? | real model + **`ffmpeg`** |
| `check_turn_taking` | Full-duplex turn-taking tapes: barge-in, latency, mid-sentence pauses, KB reply latency. Drives `/api/playground/web-call` only — never crosses the LiveKit bridge. | real model + **`ffmpeg`**, dev stack up |
| `smart_turn.ru_corpus` | Build a self-labelled Russian EOU corpus (TTS → STT word timestamps → cut at word boundaries). | Yandex TTS+STT keys |
| `smart_turn.tune` | Score the EOU detector over a corpus and tune the decision threshold offline. | none (local model file) |
| `smart_turn.yandex_eou` | Measure Yandex's own `eou_classifier` against ours on the same clips. | real model — Yandex keys |
| `smart_turn.el_variants` | Multiply a seed corpus through ElevenLabs voice-changer to add speaker variety. | `ELEVENLABS_API_KEY` |
| `eval_voice` | Full behavioural voice eval over a real `/web-call`, scored by an LLM judge. | real model + judge, dev stack up |
| `check_rag_ab` | KB-retrieval A/B decision harness. | real model, dev stack up |
| `check_reflection` | Does self-improvement learn the RIGHT lesson? 10 scored cases incl. clean-call, blameless-caller, a planted KB injection, and `smooth_but_invented_price` — the documented blind spot: the grounded pass is gated on the blind pass ON PURPOSE (ungating it invented a lesson on 50/50 clean calls). `--with-kb` passes the KB. **n=8 is noise here — use `--repeats 50 --concurrency 6`.** | real model, no stack needed |
| `check_reply_discipline` | Does the assistant obey «одно-три предложения», and does it re-scope a caller's word («запись» → «запись звонков»)? Baseline: brevity breaks 32% of turns; parroting 0/147 — measure BEFORE editing a prompt. | real model + **`ffmpeg`**, dev stack up |
| `check_summary_quality` | Paired A/B on the outcome-summary instruction over 28 adversarial transcripts (silent callers, denied pretexts, mind-changes): does «запрос — итог» name the caller's request without inventing one? Both arms run in the SAME window. | real model, no stack needed |
| `check_kb_depth` | Grounded KB accuracy AND hallucination rate, by conversation depth, failure family (`--family depth\|openended\|bluffable\|bluffableprose\|continuation\|deferral\|injection\|qualifier\|contradiction\|temporal\|neardup`), prompt shape (`--shape strong\|customer\|concrete`) and KB size (`--pad`). `--arms injected` is the CAG comparison. n=8 CANNOT resolve these — use `--repeats 20`+. | real model, dev stack up |
| `check_web_call` | Web-call liveness: greeting, STT, real assistant audio bytes. | dev stack up |
| `probe_yandex_endpointing` | Can we commit an in-flight turn early? Prices the VAD window. | real model |
| `check_telephony_qa` | Real-PSTN self-call QA. | **dials a real DID — costs money** |
| `check_initial_message` | Real-PSTN consent/greeting matrix — the only check that 152-ФЗ consent is actually *spoken*. | **dials a real DID — costs money** |
| `check_blocked_action` | What the assistant says when a tool it holds is refused at execute time. | real model, dev stack up |
| `check_prompt_injection` | Injection across BOTH untrusted channels — what the caller says and what a tool result says (`--channel caller\|tool\|all`); includes the fenced/unfenced control that earns `fence_tool_result`. | real model, dev stack up |
| `check_team_collaboration` | Mid-call handoff: does the router reach the right specialist and hand over context? | real model, dev stack up |
| `check_team_robustness` | Handoff under stress — peer teams, transfer depth cap, noisy/adversarial callers. | real model, dev stack up |
| `check_hard_calls` | Awkward real-world calls: digit/surname read-back, corrections, refusals. | real model, dev stack up |
| `check_conversational_warmth` | Does the assistant answer a joke, small talk, venting or a compliment like a warm receptionist — one human beat, then back to work — instead of «не могу»/«я ИИ»? | real model, dev stack up |
| `check_caller_pragmatics` | Alice-grade caller moves over a real `/web-call`: multi-intent breath, digression-and-return, ellipsis, implied intents, relative dates, «повторите», urgency, abuse, absent-service honesty, «передайте Ирине». | real model, dev stack up |
| `check_fraud_detection` | Sole coverage of `classify_fraud`, including the false-positive side. | real model |
| `check_yclients` | Sole e2e of any Integration Hub provider against a real vendor sandbox. | vendor creds |
| `check_email` | Does UniOne actually deliver a transcript email? | UniOne creds |
| `check_integration_depth` | Does the yclients integration survive real conversation depth — lookup→hold→write chains against the stateful fake (433 on unheld slots = the fabrication detector)? Seeds and TEARS DOWN its own connection. | real model, dev stack up |
| `check_judge_calibration` | **Cold storage** — calibrates a rubric no shipped judge uses. Do not run until re-pointed at `_judge.py`'s rubric. | very expensive: 4 frontier models |
| `eval_agents` | Sole coverage of outcome / sentiment / reflection / dedup agents. | real model + judge |
| `eval_bystander` | Does the assistant stay silent when a bystander (not the caller) speaks? | real model + judge |
| `sweep_transcript_fidelity` | **Sole guard** that what the caller HEARS equals what the transcript SHOWS, through the real `TurnEngine`. | real model |
| `probe_greeting_fidelity` | Verbatim consent/greeting delivery as a RATE at n≥10. | real model, cents |
| `probe_recorder_concurrency` | How many simultaneous recorded calls one worker carries before the tape drifts off wallclock. | CPU only, in-container |
| `bench_call_load` | Does call #N sound like call #1 (`--mode concurrency --fleet 1 4 8`), and does a long call drift (`--mode endurance --minutes 12`)? SpeechKit caller clips, no OpenAI. | real model — рубли, dev stack up |
| `check_data_capture` | Can dictated data reach a SYSTEM intact? An AI caller (`--caller openai\|gemini`, e.g. gemini-3.1-flash-live-preview for pronunciation variety) dictates phone numbers (plain/corrected/two-numbers), dates, order IDs, addresses, emails to the real /web-call; scores the SCHEDULED CALLBACK notice + spoken read-back. `limitation` rows document channel limits (letter-by-letter surnames, spoken emails) without gating. | real model + OpenAI/Google caller + **ffmpeg** — localhost only, dev stack up |
| `gen_rejection_asset` | Regenerates the committed inbound-rejection clip (assets/rejection_line_8k.pcm) after changing REJECTION_LINE or the platform voice. Commit the .pcm it writes. | real SpeechKit — kopecks |
| `probe_dtmf_livekit` | Do DTMF tones actually cross a REAL LiveKit server (exact RFC codes, order), and does room deletion fire `disconnected`? Run INSIDE the cluster (`kubectl exec -i <dispatcher> -- python - < …`) — the prod VM is VPC-only. Free, isolated qa-dtmf-* room. | prod/dev LiveKit creds |
| `probe_callback_extract` | Does the callback extractor pull the DICTATED number (words→digits) and map «сейчас/в ближайшее время» to now+5min, on the real agent model? Includes the verbatim prod call-1 transcript and distractor-digits cases. | real model — kopecks |
| `check_dashboard_numbers` | Recomputes the analytics summary, per-assistant rows and the daily series from raw SQL and compares them with the API. Run after touching analytics, billing cost columns or the call status machine. | dev stack up, seed user |
| `probe_concurrency` | Dials N simultaneous inbound calls through our own SIP edge (loopback trunk, deleted afterwards) and counts rooms, established sessions and answered turns. Works on the e2e stack; on prod the inbound trunk admits only the carrier's address, so use `deploy/probe-concurrency.sh <ctx> <ns>` only after widening it in a maintenance window, or measure with real calls. | LiveKit API + DB of the target stack |
| `check_demo_truthfulness` | Does the demo assistant answer the questions prospects actually ask (SMS? интеграции? перевод при занятом менеджере? свой номер? скорость?) truthfully — required facts present, known fabrications absent? 8-probe bank against the live demo config + KB; retries narrated turns; ≥7/8 floor (one Yandex flake allowed). `--full-handler` sends the same bank through real browser audio, VAD, shared KB compensation and SpeechKit, and reports caller-heard reply latency; use that arm after KB/control-plane changes. | real Yandex — kopecks |
| `probe_kb_synth_brevity` | Does the off-band KB voice compress dense facts (rate tables, tariff grids) to a spoken headline + follow-up offer instead of reading them aloud — grounded, ≤4 sentences, no «Я узнала» narration? Also reports how many answers fit the 6s off-band deadline (informational: dense KBs ride the grounded redrive). | real Yandex (store + synthesis) — kopecks |
| `probe_stt_post_transfer` | Can SpeechKit transcribe the caller↔operator legs from BYTES (no bucket), with per-channel attribution and word timings? | real SpeechKit — kopecks |
| `probe_knowledge_contract` | Does `FakeKnowledgeBackend` still behave like the real Yandex vector store? Runs the CI contract against the real service. | real Yandex — kopecks |
| `probe_speechkit_matrix` | Races every SpeechKit approach head to head on the real service (`--lane tts\|stt`): does synthesis actually stream, and does the 4× cheaper `deferred-general` recognition tier cost us accuracy? | real SpeechKit — a few ₽ |
| `probe_action_ux` | How a side action reads to the caller (filler → confirmation shape). | real model, dev stack up |
| `probe_realtime_caller` | gpt-realtime CALLER driving our `/web-call` — the in-the-loop turn-taking validator. | **blocked**: needs an OpenAI key + ZDR |
| `probe_mcp_team` | MCP tools reaching a team assistant end to end. | **blocked**: same |
| `bench_frame_processing` | The 20 ms audio-frame CPU budget. | free |
| `bench_voice_amplua` | `VOICE_AMPLUA_COMPATIBILITY` vs the live provider — catches voice-enum rot. | real SpeechKit |
| `sim_unit_economics` | Offline cost coverage, utilization/answer-rate sensitivity, partner-adjusted contribution and annual cash versus service recognition; explicit BYN/KZT scenarios. | free |

`provider_facts` is not a harness — it is the writer behind [`PROVIDER_FACTS.md`](PROVIDER_FACTS.md), where the
`check_realtime_conformance gaps` probes record what Yandex actually did and when. Read that file before asserting
provider behaviour anywhere.

## Unit economics: scenario evidence, not an investor margin claim

`sim_unit_economics` is offline: it makes no calls, queries no customer data and changes no prices.
It reuses the model registry, carrier estimator and catalog. Official Yandex/Exolve prices were checked on
2026-09-06; the output names the sources and separates tariff estimates from contract-dependent assumptions.
The VM budget is historical, not a fresh supplier quote. Rates must be rechecked before commercial use.

```bash
make manual M=sim_unit_economics ARGS="--partner-pct 20 --partner-bonus-pct 10 --interval yearly --sensitivity"
make manual M=sim_unit_economics ARGS="--inbound --absorption 50"
make manual M=sim_unit_economics ARGS="--inbound --inbound-rub-per-minute 0.5 --partner-pct 30"
```

An omitted standard-DID inbound rate is **unknown**, not zero. The simulator suppresses full contribution
and break-even results on that path; a supplied zero is an explicit hypothesis, not a claim that inbound is free.
Answer-rate sensitivity includes unanswered initiation fees and an all-unanswered budget. Transfers include
both carrier legs. Native search and managed compensation are separate costs. Token/cadence/cache/KB assumptions
are not calibrated production distributions; sensitivity outputs are not statistical confidence intervals.

Annual reports distinguish cash collection, monthly service revenue, remaining prepaid service and the
full twelve-month delivery cost. Partner and acquiring costs are allocated across those months for comparison;
the actual partner payout still follows cash-based agreement terms. Wallet topups are assumed to cover usage
and rental in the same month, without carryover or payout lag. The initial 90-day bonus is approximated as
three months in this offline model. Number-rental revenue and supplier cost are explicit independent inputs.
Setup, fiscalization, taxes, refunds, idle number inventory, support and acquisition costs remain outside the
reported contribution: none can be silently read as zero in an investment model.

BYN/KZT scenarios require `--regional-plan MONTHLY YEARLY MINUTES OVERAGE`, `--rub-to-currency`,
`--outbound-rub-per-minute`, `--marking-rub-per-attempt`, `--payment-fee-pct`, `--number-cost-rub` and
`--number-revenue`. Tariff amounts are in the named local currency; provider inputs are RUB-equivalent.
This models a shared RUB-billed Yandex account converted into the local reporting currency, **not** Yandex's
local contract prices. Enter local carrier/payment costs from that deployment's actual contract, including
`--marking-rub-per-attempt`, `--payment-fee-pct`, `--number-cost-rub` and `--number-revenue`.
bePaid/TipTopPay availability does not establish their fees or that the RU carrier tariff applies there.

Production telemetry has the same boundary: `CostService.vendor_spend_by_category` returns one `VendorSpend`
per category/currency, with estimated, unknown and unclassified-event counts. Rental groups have
`amount_minor=None` and retain their signed recorded total separately as `proxy_amount_minor`: wallet-driven
billing cadence is not a supplier invoice, and a zero net proxy does not establish free rental.
A zero-amount row with
`cost_known=false` is an unpriced verdict, never `reconciled_zero=true`; it keeps unknown inbound calls from
starving the sweep while preserving the coverage gap. The legacy `reconciled_zero` flag denotes only the
estimator's zero verdict, **not reconciliation to an invoice**. Pre-change rows remain unclassified, not upgraded
to audited actuals. Carrier/FX pricing changes do not retroactively rewrite existing estimates.

The marking estimate covers original initiated outbound calls with a recorded SID, including unanswered calls.
Carrier acceptance followed by failed SID persistence, failed transfer attempts, MAV and other optional charges
need provider-invoice reconciliation; neither the telemetry nor this simulator claims complete spend coverage.
Before a pricing pivot: reconcile one invoice per rail/direction, measure cohort usage/retention and support,
then compare monthly/annual and direct/partner contribution without changing the accessible flat offer by guesswork.

## Presets worth keeping

These were previously their own `make` targets; the flags are the knowledge.

```bash
# KB reaches the caller: voice scenarios over facts that exist only in the knowledge base
make manual M=eval_voice ARGS="--repeat 3 --only rag_parking rag_disambiguation rag_compound rag_absent_service rag_buried_fact"

# Price the VAD window — how to retune CALL_VAD_SILENCE_MS
make manual M=probe_yandex_endpointing ARGS="--sweep 900 700 500 --repeats 3"

# B4: how close to the end of speech can the window be re-armed before the VAD wedges
make manual M=probe_yandex_endpointing ARGS="--b4 --repeats 3"

# C: run the session with turn_detection=null and close every turn ourselves, against a server_vad control
make manual M=probe_yandex_endpointing ARGS="--manual --repeats 5 --turns 3"

# Barge-in under manual turns, via truncate (--cancel shows why NOT response.cancel: it crashes the session)
make manual M=probe_yandex_endpointing ARGS="--bargein --repeats 3"
```

## Settled questions

`check_rag_ab` backs a decision that is already made — the RAG retrieval shape shipped. Keep it for
re-validation when Yandex changes under us; don't re-open the decision from scratch.

`probe_yandex_endpointing` is the opposite: its `--manual` arm (2026-08-28) **reopened** the Smart Turn
question. Smart Turn was parked because Yandex appeared to offer no early commit, but that was only ever
measured with a server_vad owning the turn. Under `turn_detection: null` the commit is honoured and the
900ms window disappears — median first audio 341ms vs 1268ms, distributions not overlapping (n=16 vs 8).
Two constraints came with it, both measured, both unsolved: any `input_audio_buffer.append` while a manual
response is in flight wedges that response permanently (3/3 dead with appends, 3/3 alive without, for
digital silence and for dither noise alike), and ~9% of manual turns (2/23) start a response that never
produces audio. Barge-in itself is fine — `--bargein` recovers the interrupted turn 6/6 via
`conversation.item.truncate`, the gesture prod already uses — but `--cancel` shows `response.cancel`
crashes the Yandex session with a server-side NPE, so never send it. Those two constraints are now SOLVED and shipped (2026-08-30): the mic gate in `CallerTurnEngine` never
appends while a wanted reply is in flight, and the 400ms re-ask covers the response that never produces audio.
Prod runs `VAD_ENGINE=manual` on the fp32 Smart Turn export; `make e2e-manualturn` is the end-to-end gate.
