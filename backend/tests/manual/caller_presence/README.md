# Local caller-presence model

This offline tool rebuilds the private carrier onset model. It does not recognize words, grant consent, replace endpointing or suppress audio. Browser input keeps its existing speech gate. Serving and training share `telephony/caller_presence.py:CallerFeatures`.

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

The evaluator replays every mixture from its declared WAV parents, verifies decoded/resampled identities, and compares resulting audio and intervals before inference. It records actual debounced onsets, missed/late caller onsets and sustained false presence after caller speech, separately from the existing APM phrase-continuation behavior. Empty/truncated stimuli and missing negative tails cannot pass. The focused tests contain defective-detector and source-lineage controls.

Run with backend dependencies in isolated test infrastructure, for example after starting the existing warm test stack:

```sh
docker exec -e PYTHONPATH=/app alloya-test-warm-runner python -m tests.manual.caller_presence.evaluate \
  --manifest output/acoustic-repro-20261102/independent-bank/bound-manifest.json \
  --data-root output \
  --model src/handlers/call_helpers/telephony/assets/caller-presence.onnx \
  --output output/caller-presence-validation
```

Retain failures and original denominators. Do not refit or retune on a confirmation bank and still call it independent. Offline discrimination, live transcript provenance, audible interruption and persisted action outcomes are separate checks. A changed model, threshold or feature recipe requires matched complete browser/SIP conversations, including quiet corrections, withdrawal, echo and recovery. Consent remains with existing transcript/action owners.

The older development history is retained under `turn-control-bank-20261101`, `turn-control-repair-20261101`, `sip-reference-owner-20261101`, `turn-codec-20261101` and `acoustic-integration-20261101` in `backend/output`. Those results are not new holdouts. Current comparison results and failures belong in `acoustic-repro-20261102/RESULTS.txt`.
