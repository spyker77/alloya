# Manual harnesses

Run-on-demand checks against **real** services — the real model, the real telephony leg, the
real dev stack. None of them run in CI: they cost money or need a stack that CI does not have.

```bash
make manual M=<harness> [ARGS="..."]
```

`make manual` with no `M` prints a pointer back here. Output is unbuffered, so long runs stream.

## Harnesses

| `M=` | What it answers | Costs / needs |
| --- | --- | --- |
| `check_realtime_conformance` | Do the Yandex realtime protocol assumptions the handlers depend on still hold (barge-in truncate, no audio after `end_call`, tool-result ordering)? | real model — `YANDEX_API_KEY`, `YANDEX_FOLDER_ID` |
| `check_control_conformance` | Does the control-plane classifier still route / END / ESCALATE accurately, per category floor? | real model — same keys |
| `check_write_chain` | Does the real in-call model finish a lookup→write chain, and refuse to write a slot it was just told is taken? | real model + **`ffmpeg`** |
| `check_turn_taking` | Full-duplex turn-taking tapes: barge-in, latency, pauses, dead air. | dev stack up |
| `eval_voice` | Full behavioural voice eval over a real `/web-call`, scored by an LLM judge. | real model + judge, dev stack up |
| `check_rag_ab` | KB-retrieval A/B decision harness. | real model, dev stack up |
| `check_kb_depth` | Grounded KB accuracy by conversation depth and by failure family (`--family depth\|qualifier\|contradiction\|temporal\|neardup`, `--kb-file` for a real customer document). | real model, dev stack up |
| `check_web_call` | Web-call liveness: greeting, STT, real assistant audio bytes. | dev stack up |
| `bench_cascade_latency` | Is a cascaded STT→LLM→TTS pipeline affordable versus the realtime socket? | real Yandex |
| `probe_yandex_endpointing` | Can we commit an in-flight turn early? Prices the VAD window. | real model |
| `check_telephony_qa` | Real-PSTN self-call QA. | **dials a real DID — costs money** |
| `check_initial_message` | Real-PSTN consent/greeting matrix — the only check that 152-ФЗ consent is actually *spoken*. | **dials a real DID — costs money** |
| `check_blocked_action` | What the assistant says when a tool it holds is refused at execute time. | real model, dev stack up |

## Presets worth keeping

These were previously their own `make` targets; the flags are the knowledge.

```bash
# KB reaches the caller: voice scenarios over facts that exist only in the knowledge base
make manual M=eval_voice ARGS="--repeat 3 --only rag_parking rag_disambiguation rag_compound rag_absent_service rag_buried_fact"

# Price the VAD window — how to retune CALL_VAD_SILENCE_MS
make manual M=probe_yandex_endpointing ARGS="--sweep 900 700 500 --repeats 3"

# B4: how close to the end of speech can the window be re-armed before the VAD wedges
make manual M=probe_yandex_endpointing ARGS="--b4 --repeats 3"
```

## Settled questions

`probe_yandex_endpointing` and `check_rag_ab` back decisions that are already made — Smart Turn
is parked on Yandex having no early commit, and the RAG retrieval shape shipped. Keep them for
re-validation when Yandex changes under us; don't re-open the decisions from scratch.
