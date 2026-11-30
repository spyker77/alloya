# Voice harness experiments

These results belong to the integrations, recordings and scorers used on the dates below. For runnable commands, fixtures and costs, start with the [manual harness guide](../../backend/tests/manual/README.md). Some runs cite private artifacts outside the source distribution.

## Retired provider probes

Historical Max protocol and endpointing investigations were retired from active QA.
Their sources remain at Git `5db8e3bd` (`check_realtime_conformance` and `probe_yandex_endpointing`),
with dated observations in `PROVIDER_FACTS.md` and original source snapshots in retained runs.
Reconstruct that isolated baseline only to reconsider STS. Its wire behavior is not native
application evidence; current turns, actions and handoffs use the [native handler banks](../../backend/tests/manual/HARNESSES.md#speechkit-and-native-handler-checks). Direct-provider baselines using the shared prompt assembler do not receive the native per-turn clock; supply an explicit scenario date before any date-sensitive baseline reuse.

The 2026-10-06 consolidation also retires `probe_control_latency`,
`probe_generation_streaming`, `probe_greeting_fidelity`, `sweep_transcript_fidelity`
and `eval_bystander`; their sources and scorer controls remain at Git `d69da89c`.
They measure retired classifier/Max/Responses paths, not shipped cascade behavior.
Use `check_core_bank`/`check_conversations` for native conversations, the existing
SpeechKit `handler-chain`/`grounded-chain` lanes for generation comparisons, and
`noise_bank.check_noise_bank` plus `e2e-noisebank` for bystander/noise outcomes.
General isolation and physical-PSTN delivery remain separate, unqualified boundaries.
`check_prompt_injection` is retired at Git `2989b8da`: its Responses-path output stripping
cannot certify native delivery. Caller extraction/override/impersonation/cross-account,
hostile tool results and benign data now run through `check_tool_loading --set security`;
catalog and KB injection use the same handler and scorer. Legal-policy wording and poem
length were not security boundaries and are not carried forward as safety assertions.
`probe_stt_post_transfer` is absorbed by `probe_speechkit_matrix --lane stt`, which
already exercises mono/stereo byte input and the recognition tiers. Transcript
error scoring lives in `_spoken.py:word_error_rate` with its previous normalization
unchanged; it no longer imports a raw-provider experiment.

The rescue-only `probe_kb_synth_brevity` and `check_kb_answer_screen` entry points are retired.
Their investigations remain recoverable at Git `8e588595`; production has no KB answer/cleanup
API retained for them. Ingest/storage/search return evidence, and native generation owns answers.

## Voice ranking and listener calibration

The historical Lera/Marina 2026-09-21 pilot captured 216/216 recordings, but the grouped audio judge is
**not calibrated for voice selection**: 405/432 verdicts returned and 102/125
identical-audio groups had different ratings, despite passing the small explicit
controls. The 2026-09-22 single-clip calibration also failed: 84 structured verdicts
from 138 planned slots. After the account refill, two further audio requests
disconnected; 14 unstarted slots remain. All six development silence controls
invented speech; unchanged audio received lower texture scores under incompatible
text context. The original evidence is retained in
`backend/output/voice-calibration-20260922.oT73yI/RESULTS.md`.

A separate low-thinking pilot isolated blind acoustic scoring from contextual
appropriateness: 58/58 requests returned, silence abstention passed 10/10 and
wrong-context detection 6/6. However, flattened pitch was detected in only 1/4
pairs and rhythm repeats disagreed. This instrument remains unsuitable for voice
ranking; no new synthesis or production setting changed. Candidate-held-out clips,
per-axis coverage, usage and limitations are in
`backend/output/voice-calibration-20260922.oT73yI/REFILL_RESULTS.md`. Do not regenerate
the full voice bank until the evaluator passes the retained rejection controls.
No new synthesis or production voice change. Keep this scorer diagnostic, not an
automatic promotion gate or public ranking; returned scores are not validated scores.

The October 3 saved-audio calibration (`backend/output/el-reuse-20261003.vvB5Ej/prosody`)
returned 60/60 assessments without new synthesis. One pitch/rhythm instruction adaptation
improved flattened-pitch detection from 1/4 to 4/4, including the reserved donor, but
failed the predeclared repeatability gate: identical chopped speech scored rhythm 1→4.
Silence rejection passed 12/12 and separate wrong-context detection 4/4. Two donor
utterances and clean audio do not qualify voice ranking or telephone prosody.

The v1 corpus also omitted an entrance fact from the slow-readback context while
prescribing it in the reply. `contextual-readings-v2` corrects that context for
future captures; never rewrite the frozen v1 manifest. The retained report is
`backend/output/voice-sound-20260921/RESULTS.md`.

An offline saved-LiveTTS listening pilot is prepared in
`backend/output/acoustic-preference-20261014.Cc6UpK/RESULTS.txt`: 32 trials,
embedded audio and local JSON export, with naturalness separate from clarity.
Browser instrument responses are explicitly synthetic; no human ratings or trained
evaluator are claimed. Independent labels calibrate automation and periodic drift
checks, not a per-iteration listening requirement. Flatter pitch is not automatically
inferior speech; retain listener disagreement and the earlier failed model controls.

## Tool catalogs and vendor trials

The 2026-09-13 five-account bank retained 54 attempts: 8/27 flat and 4/27 progressive
contract passes. Separate SpeechKit ASR of every passing playback confirmed its
key answer. Progressive loaded the right namespace in its four discovery executions,
but often never reached discovery; no progressive write reached the synthetic vendor.
Neither "no duplicate writes" nor a successful function name certifies those missing
outcomes. The initial one-shot interruption gate was insufficient; corrected follow-up
traces distinguish cancelled old requests from a newly issued wrong-branch read.
Retain original and follow-up evidence separately. Production remains flat.

The 2026-10-05 native extension captured 54/54 attempts across 12/30/60 schemas
with reused caller PCM. Raw combined hard/semantic scores were flat 20/27 and
progressive 12/27, not a reliability ranking. Only 13/18 intended interruption
boundaries fired; one audio-verification timeout and disputed semantic judgments
remain visible. Records exposed booking before consent, a fresh booking after
withdrawal and an extra wrong-branch read. Strict schema refusals also led to
unnecessary customer clarification instead of model argument repair. None was
promoted or repaired in production by this QA-only extension. Current manifests,
audio, costs, timings and limitations are retained in ignored
`backend/output/tool-outcomes-20261005.8NqUKb/RESULTS.md`.

The 2026-10-09 typed continuation retained 26/26 attempts: 4 small, 6 medium and
16 near-limit. Raw whole-journey scores were flat 9/13 and typed 8/13, with a
confirmed judge false failure and a disputed follow-up promise retained separately.
Near-limit scores were 7/8 versus 5/8; typed created an actual unrequested note.
Both arms read a CRM before the caller chose an account in the small ambiguity
case. Typed reduced serialized generation tool-payload bytes, not demonstrated
schema-token cost, but increased generation calls, total input tokens and the known
product-cost subtotal; no consistent latency advantage was established.
Both discovery arms are now retired; no serving change was promoted. Exact records, heard speech, costs, cohort source
identities and independent adjudication: `backend/output/webmcp-discovery-20261009.jARfvp/RESULTS.txt`.

No native connections or YCLIENTS credentials were configured in the local stack
at the 2026-10-05 preflight. Each connector's real certification is therefore blocked,
not passed by the synthetic MCP comparison. Credentials alone do not enable a provider.

## Synthetic caller experiments

The 2026-09-12 exploratory bank retained all 60 attempts (ten existing scenario
adaptations × three repeats × two callers), source snapshot, events and paced WAVs
under ignored evidence `live-caller-final.pS7LVB`. Live remains opt-in: it produced
targeted overlap in two of three colouring-to-manicure calls, but often advanced
multi-step scenarios before substantive answers. Neither actor is a reliable scorer.
Global overlap can come from a greeting; silence-timeout and unintended actions must
fail even when a semantic judge accepts the eventual answer. Review target-phrase
timing, execution notices and terminal frames separately.

The original 2026-10-22–23 scorer qualified six directed journeys across both models,
plus one retained instrument abort before a delivered withdrawal. The 2026-10-23
item-span audit supersedes that timing clearance: all seven lack exact ownership
inside mixed frames, so precise selected-target overlap cannot be reconstructed.
Independent whole-recording ASR corroborates the six spoken outcomes and natural
endings, including cancellation; it cannot recover those item boundaries. Original
results stay intact. This is not real telephone booking persistence. Earlier
autonomous results remain 0/6. See
`backend/output/qa-evidence-repair-20261023.mPh1IU/RESULTS.txt` and
`backend/output/qa-item-spans-20261023.78no81/timing-verdict.json`.
Two fresh directed withdrawal calls qualify with exact item spans and recognized
speech on both sides. Mini/Max selected-word overlaps are0.348/0.283s; Max repeats
the withdrawal. Both accept cancellation and end naturally. These are browser
simulations, not persisted telephone callbacks. The same report retains the initial
failed local preflight and a Vitals caption-timing false rejection: separate
same-recording reassessment qualifies both captures, without rewriting the red gate
or clearing its six extraction errors. A24-master v4 delivery pilot preserves
settings/hashes and independent word checks; requested tags are not acoustic labels.
The private `backend/output/eleven-interruptions-20261022.iODv44/replay` bundle retains
64 lossless caller excerpts, six heard targets, independent transcripts/word timings,
source hashes and original failures. All caller excerpts decode bit-for-bit through
the existing `check_turn_taking.py:_decode_clip`, without ElevenLabs access. Reuse
individual clips at declared journey triggers, not an old whole-call wall clock.

The 2026-10-23 retained-corpus RU check adds actual SIP callback persistence: one child
was scheduled after consent and cancelled after withdrawal. Its confirmation nevertheless
played to the end during caller speech; do not confuse task completion with prompt
interruption. Browser normal/withdrawal cases completed, a separate SIP case failed
recognition; eight of12 planned slots were then unstarted. The private
`backend/output/credit-window-20261023.ykQmQQ/replay-index.json` binds received recordings,
source identity and receipts. `delivery-review-v3.json` retains target/word timing and
independent offline recognition; the original ASR disagreement and failed run remain.
No subscription is needed to decode/reuse the saved recordings. See that run's
`RESULTS.txt`; this is not general latency, autonomous-caller or production clearance.

The separate `backend/output/sip-interruption-20261023.fRlWnW/RESULTS.txt` completes
those eight slots on the unchanged frozen runtime: all ended naturally without
recorded callback/opt-out side effects. Retain the original seven complete/one failed
mechanical verdicts and two SIP generation-protocol recoveries. Timestamp recovery
must match the actual saved sender input, including padding before resampling—not a
freshly resampled near-copy. Offline adjudication does not overwrite live failures.
The rejected partial-text early-stop proposal did not repair SIP interruption delay;
these calls do not establish that repair or a general latency improvement.

The 2026-10-22 saved-audio screen found that both models deferred a manual response
during incoming speech even with `create_response=false` and
`interrupt_response=false` acknowledged. Mini also deferred with null turn detection.
This is observed compatibility behavior, not proof that every ElevenLabs transport
has this limitation. Retain controlled recordings for precise interruption gates.
Evidence: `backend/output/eleven-interruptions-20261022.iODv44/RESULTS.txt`.

## Historical retrieval and endpointing comparisons

`check_rag_ab` preserves a historical retrieval comparison, not the current serving architecture.
Its standalone STS arm offers `file_search`; its Responses arm uses managed retrieval; its explicit-search
arm supplies fenced chunks. Application web calls now exercise native STT → generation → LiveTTS and
cannot certify the retired STS arm. The serving runtime owns retrieval before generation; there is no
`KnowledgeBackend.answer` or parallel off-band answer. Reuse the retained comparison when a provider
changes, but qualify current grounding through complete native handler outcomes.

STS endpointing observations and their original probes are preserved at Git `5db8e3bd`
and in `PROVIDER_FACTS.md`. They are historical provider measurements, not native settings.
Use `check_turn_taking`, the cached caller holdout and `make e2e-manualturn` for current
turn ownership; retain live and physical-PSTN evidence separately from fake-stack results.

## Historical audio fixture

The initial commit (`7079ff53`) bundled the [ElevenLabs Nicole speech sample](https://github.com/elevenlabs/examples/blob/07454da05a9265bb008a5024771cf51ae2f66eb3/speech-to-text/python/quickstart/assets/audio.mp3) as `backend/tests/test-audio.mp3`. Copies in Git history carry the following [MIT license](https://github.com/elevenlabs/examples/blob/07454da05a9265bb008a5024771cf51ae2f66eb3/LICENSE).

Copyright (c) 2024 ElevenLabs

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
