# Local caller-presence model

This offline tool rebuilds the private carrier reference model. Serving combines it with the existing general speech gate; the reference classifier alone is not a speech detector. The 3 November continuous-noise regression and retained clipped-stop limitation are documented in `backend/output/noisy-turn-repair-20261103/`. The model does not recognize words, grant consent, replace endpointing or suppress audio. Browser input keeps its existing speech gate. Training and raw-model evaluation share `telephony/caller_presence.py:CallerFeatures`; those raw-model scores do not qualify the serving composition or complete conversations.

## Rebuild the retained candidate

From the repository root:

```sh
uv venv --python 3.12.15 backend/output/caller-presence-env
uv pip sync --python backend/output/caller-presence-env/bin/python backend/tests/manual/caller_presence/requirements.txt
PYTHONPATH=backend backend/output/caller-presence-env/bin/python -m tests.manual.caller_presence.train \
  --manifest backend/tests/manual/caller_presence/training.json \
  --data-root backend/output \
  --output backend/output/caller-presence-rebuilt
```

Use a new output directory. The recipe names 82 original PCM sources and three native SIP captures (metadata plus two streams each): **91 private input files**. Preserve these paths and hashes when copying `backend/output` to another machine. The JSON recipe, pinned dependencies and current source are tracked; recordings remain private and ignored. Missing or altered inputs stop the build. No historical Python training scripts, model pickle, provider requests or credentials are needed.

The fit uses 60 original training compositions plus measured codec echo with known caller mixtures. Only training rows fit weights. The fixed seed, class/domain weighting and export settings are in `training.json`. `train.py:export` contains the pinned converter's boolean-attribute compatibility adjustment; serving does not patch ONNX. The report records training-matrix, label, sample-weight, source and model hashes, and compares sklearn/ONNX decisions. It must reproduce the bundled 51,165-byte model, SHA256 `2935e86adb097a15749cde02022abf84e648c6b5ea641739a8be289ad7b92794`, at threshold `0.9286234045055733`. It never replaces that asset automatically.

Two from-audio rebuilds on 2 November reproduced that model exactly, including a fresh pinned environment and separate code/data workspace containing only the 91 declared inputs. Evidence: `backend/output/acoustic-repro-20261102/{first-rebuild,clean-rebuild}/result.json`. This is same-Mac clean-environment reproduction, not proof across operating systems or CPU architectures.

## Validate without teaching to the test

Freeze recordings, source families, composition recipes, expected intervals, threshold and model before scoring. Keep development/calibration recordings and their derivatives in the seen-source catalogue. New recordings of an already inspected synthetic voice are not new speakers. Synthetic echo paths and audiobook speech do not establish physical PSTN or spontaneous-conversation performance.

The evaluator replays every mixture from its declared WAV parents, verifies decoded/resampled identities, and compares resulting audio and intervals before inference. It records actual debounced onsets, missed/late caller onsets and sustained false presence after caller speech, separately from the existing APM phrase-continuation behavior. Empty/truncated stimuli, missing negative tails and a bridge still speaking at the end cannot pass. The declared event-delay bound also limits continuous bridge speech in labelled negative spans after the existing 100 ms label grace; adding silence at file end cannot hide a latched continuation. These are evaluation limits, not serving timers. The focused tests contain defective-detector and source-lineage controls.

Run with backend dependencies in isolated test infrastructure, for example after starting the existing warm test stack:

```sh
docker exec -e PYTHONPATH=/app alloya-test-warm-runner python -m tests.manual.caller_presence.evaluate \
  --manifest output/acoustic-repro-20261102/independent-bank/bound-manifest.json \
  --data-root output \
  --model src/handlers/call_helpers/telephony/assets/caller-presence.onnx \
  --output output/caller-presence-validation
```

Retain failures and original denominators. Do not refit or retune on a confirmation bank and still call it independent. Offline discrimination, live transcript provenance, audible interruption and persisted action outcomes are separate checks. A changed model, threshold or feature recipe requires matched complete browser/SIP conversations, including quiet corrections, withdrawal, echo and recovery. Consent remains with existing transcript/action owners.

In causal playback comparisons, also verify that annotated caller audio reaches recognition exactly once. Passing an onset-delay bound does not excuse losing the beginning of a correction outside the existing audio buffer. Compare each policy's own emitted reference, received input and forwarded samples; another policy's post-clear recording cannot prove this contract.

The older development history is retained under `turn-control-bank-20261101`, `turn-control-repair-20261101`, `sip-reference-owner-20261101`, `turn-codec-20261101` and `acoustic-integration-20261101` in `backend/output`. Those results are not new holdouts. Current comparison results and failures belong in `acoustic-repro-20261102/RESULTS.txt`.

The validation recipe also supports bounded echo-path changes and whole-input segments with gain, hard clipping and PCM/G.711 μ-law/A-law transitions. These transformations include caller speech; encoding only the echo is not codec qualification. A-law replay uses the backend image’s existing FFmpeg, checks exact output duration and retains composed hashes. Original recipes remain byte-identical. Use the same image to reconstruct a bank.

The 2 November continuation investigation is retained under `backend/output/acoustic-continuation-20261102/`. Its original 88-recording bank is now development evidence. New condition variants reuse those voices; the separately frozen 14-clip human confirmation bank contains unused recordings of previously inspected readers, not unseen speakers. The confirmation bank reuses a known reference voice; its provenance addendum corrects the original manifest's inherited builder/condition metadata without rewriting scored inputs. Clipping-augmented fits were rejected and do not replace the bundled model.

Use the corrected `*-boundary-score` results: classifier/bridge totals are 88/85 of 88 original variants, 86/81 of 88 condition extensions and 84/80 of 84 fresh-recording variants. Earlier scores omitted prolonged bridge speech or its closing frame and remain retained as superseded measurements. Fixed-input reentry failures do not automatically survive causal playback cancellation. Complete calls, quiet-reentry controls, semantic failures, gates and scope limits are consolidated in that run’s `RESULTS.txt`.

The later combined clipping/reference-band fit is rejected. Its aggregate fixed-recording gains and byte-exact reconstruction remain in `backend/output/voice-programme-20261102/`, but a causal playback replay missed a clipped short «стоп» that the bundled model detects in 160 ms. Exact received audio confirms the regression: the candidate only detects the caller on a capture where the previous model has already cleared playback. Do not validate a replacement solely against a baseline policy’s post-clear recording. Retain this known regression and its paired waveform/reference under `backend/output/turn-lifecycle-20261102/`; it is inspected engineering evidence, not a fresh holdout. The bundled model and matching recipe remain the reproduced 51,165-byte version above.

Shared speech-model state experiments from 3–4 November are retained in `backend/output/voice-architecture-20261103/RESULTS.txt`. One replacement recovered a clipped stop and rejected four noisy-playback controls, but causal replay lost 520/260 ms from two quiet callers despite passing the onset-delay bound. Separate onset calibration still lost 520/240 ms. Scalar fusion, human-data augmentation and increased capacity did not qualify replacements. Keep the original failures, calibration corrections and separate confirmation partition; these experiments do not change the bundled model or establish complete-call clearance.

Balanced caller/reference augmentation with static versus changing acoustic paths was tested on 4 November; recipes, model identities and failures are retained in `backend/output/caller-echo-balanced-20261104/RESULTS.txt`. Better calibration scores did not preserve quiet callers: causal playback lost 520/880 ms of their opening audio. Retaining the existing speech gate and calibrating the replacement threshold repaired the noise regression but not those losses. Neither fit replaces the bundled model; the confirmation reader and live conversations remain unstarted for these rejected candidates.
