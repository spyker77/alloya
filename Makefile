fmt_cmd  = uv run --project backend ruff format backend --config backend/pyproject.toml
lint_cmd = uv run --project backend ruff check backend --config backend/pyproject.toml
lang_cmd = uv run --project backend python backend/scripts/detect_english_model_strings.py
stale_cmd = uv run --project backend python backend/scripts/detect_stale_harness_calls.py
tail_cmd = uv run --project backend python backend/scripts/detect_unreachable_module_tail.py
matrix_cmd = uv run --project backend python backend/scripts/check_behaviour_matrix.py
voice_cmd = uv run --project backend python backend/scripts/detect_caller_facing_jargon.py
error_copy_cmd = uv run --project backend python backend/scripts/detect_http_error_copy.py
docstring_cmd = uv run --project backend python backend/scripts/detect_private_docstrings.py
harness_cmd = uv run --project backend python backend/scripts/detect_harness_imports.py
mirror_cmd = uv run --project backend python backend/scripts/mirror_tests.py
shell_cmd = bash -n deploy/livekit/*.sh
dc       = docker compose

# $$$$ is the recipe shell's PID: one compose project per invocation, so concurrent runs share nothing.
test_project = alloya-test-$$$$
e2e_project  = alloya-e2e-$$$$
test_log     = $${TMPDIR:-/tmp}/alloya-test-$$$$.log
warm_project = alloya-test-warm
warm_runner  = alloya-test-warm-runner
warm_dc      = HOST_UID=$$(id -u) HOST_GID=$$(id -g) $(dc) -p $(warm_project) -f compose.test.yml
e2e_log      = $${TMPDIR:-/tmp}/alloya-e2e-$$$$.log

.DEFAULT_GOAL := help

# The one list of fake-stack e2e suites. E2E stays OUT of `make all` and CI by product decision
# (developer velocity + credits). Run the affected target locally when a change touches its risk surface;
# use `make e2e-matrix` for cross-cutting telephony/media changes or a release whose delta warrants it.
E2E_CORE_MARKERS     = telephony or medialoss or transfer or write or chain or recording
E2E_FAULTS_MARKERS   = shapes or stall or webstall or kbrace or barge or playback
E2E_JOURNEYS_MARKERS = handoff or escalate or reroute or liveevents or manualturn or webturns or webbarge
E2E_ECHO_MARKERS     = echo or echotalk or replyecho
E2E_MONOLOGUE_MARKERS = monologue
E2E_MATRIX_SELECT = e2e and ($(E2E_CORE_MARKERS) or $(E2E_FAULTS_MARKERS) or $(E2E_JOURNEYS_MARKERS) or $(E2E_ECHO_MARKERS) or $(E2E_MONOLOGUE_MARKERS))
E2E_MATRIX_STACKS = e2e-core e2e-faults e2e-journeys e2e-carrier-echo e2e-carrier-monologue
# Single-suite targets (e2e-stall, e2e-handoff, e2e-echo, ...) stay for focused runs.
# Suites held out of the matrix: they bill real vendor spend.
E2E_SPEND_SUITES = e2e-kb-grounding e2e-concurrency e2e-noisebank e2e-benchmark


.PHONY: help all lint fix test build \
        backend-lint backend-fix backend-test backend-test-warm backend-test-changed backend-test-warm-down backend-purge-test manual \
        $(E2E_MATRIX_STACKS) $(E2E_SPEND_SUITES) e2e-all e2e-matrix e2e-clean e2e-identity \
        frontend-install frontend-ci frontend-generate frontend-relock \
        frontend-dev frontend-build frontend-check frontend-lint \
        frontend-format frontend-test frontend-tech-debt generate-api check-api \
        up up-d up-fresh down logs logs-frontend shell db-shell \
        migrate-state migrate-check migrate-gen migrate-run \
        seed generate-api compensation-report manual-measured simulate scan-tapes tape-fixture autopilot-draft \
        purge-app purge-all \
        helm-render-prod k8s-prereqs k8s-build k8s-load k8s-up k8s-down \
        k8s-logs k8s-logs-worker k8s-ps k8s-template

help:  ## Show this help
	@awk 'BEGIN{FS=":.*##"; printf "\nUsage: make \033[36m<target>\033[0m\n\n"} \
		/^[a-z][a-z0-9_-]*:.*##/{printf "  \033[36m%-22s\033[0m %s\n",$$1,$$2} \
		/^# === /{s=$$0; sub(/^# === /,"",s); sub(/ ===$$/,"",s); printf "\n\033[1m%s\033[0m\n", s}' $(MAKEFILE_LIST)

# === Top-level (runs both backend + frontend) ===

all: lint test frontend-build  ## Everything CI runs (lint + test + frontend build, both sides)

lint: backend-lint check-api frontend-lint frontend-check  ## Lint backend + frontend (+ OpenAPI drift, as CI does)

fix: backend-fix frontend-format  ## Auto-fix backend + frontend

test: backend-test frontend-test  ## Test backend + frontend

build:  ## Build all docker compose images (dev stack)
	$(dc) build

# === Backend ===

backend-lint:  ## Ruff format check + lint check + model-facing language check
	$(fmt_cmd) --check --no-cache
	$(lint_cmd) --no-cache
	$(lang_cmd)
	$(stale_cmd)
	$(tail_cmd)
	$(voice_cmd)
	$(error_copy_cmd)
	$(docstring_cmd)
	$(harness_cmd)
	$(matrix_cmd)
	$(shell_cmd)

backend-fix:  ## Ruff format + lint --fix
	$(fmt_cmd) --no-cache
	$(lint_cmd) --fix --no-cache

backend-test:  ## Full backend test suite (compose stack)
	@for p in $$($(dc) ls -aq | grep -E '^alloya-test-[0-9]+$$' || true); do \
		kill -0 $${p##*-} 2>/dev/null && continue; \
		echo "reaping test stack $$p left by a finished run"; \
		$(dc) -p $$p -f compose.test.yml down -v --remove-orphans >/dev/null 2>&1 || true; \
		rm -f $${TMPDIR:-/tmp}/$$p.log; done
	trap 'if grep -q "PYTEST_EXIT=" $(test_log) 2>/dev/null && ! grep -qE "^(FAILED|ERROR) " $(test_log); then rm -f $(test_log); $(dc) -p $(test_project) -f compose.test.yml down -v; else echo "Test stack $(test_project) and log $(test_log) preserved until the next make backend-test"; fi' EXIT; \
	trap 'exit 130' INT; trap 'exit 143' TERM; \
	HOST_UID=$$(id -u) HOST_GID=$$(id -g) $(dc) -p $(test_project) -f compose.test.yml run --build --rm backend-test 2>&1 | tee $(test_log); \
	if grep -q 'PYTEST_EXIT=0' $(test_log); then status=0; else \
		status=1; grep -q 'PYTEST_EXIT=' $(test_log) || echo 'FAILED: pytest reported no verdict — the suite never ran'; fi; \
	exit $$status

caller-actors:  ## Synthesize caller-side rig fixtures with the Gemini TTS caller actor (director's notes in backend/tests/manual/synthesize_caller_actor.py); needs GOOGLE_API_KEY. Use ONLY=id to pick one.
	uv run --project backend --with google-genai python backend/tests/manual/synthesize_caller_actor.py $(if $(ONLY),--only $(ONLY),)


backend-test-warm:  ## Iterate on a kept-warm test stack: no stack start, migrations only when they change, no coverage. The gate stays backend-test.
	@set -e; \
	deps=$$(cat backend/Dockerfile backend/pyproject.toml backend/uv.lock | shasum | cut -d' ' -f1); \
	if [ "$$(docker exec $(warm_runner) cat /tmp/deps 2>/dev/null)" != "$$deps" ]; then \
		$(warm_dc) build -q backend-test; \
		docker rm -f $(warm_runner) >/dev/null 2>&1 || true; \
		$(warm_dc) up -d --wait db-test valkey-test storage-test >/dev/null 2>&1; \
		$(warm_dc) run -d --no-deps --name $(warm_runner) backend-test sleep infinity >/dev/null; \
		docker exec $(warm_runner) sh -c "echo $$deps > /tmp/deps"; \
	fi; \
	$(warm_dc) up -d --wait db-test valkey-test storage-test >/dev/null 2>&1; \
	migrations=$$(cat backend/alembic/versions/*.py | shasum | cut -d' ' -f1); \
	if [ "$$($(warm_dc) exec -T db-test cat /tmp/migrations 2>/dev/null)" != "$$migrations" ]; then \
		$(warm_dc) up -d --wait --force-recreate db-test >/dev/null 2>&1; \
		docker exec $(warm_runner) sh -c 'python -m scripts.check_test_environment && alembic upgrade head' >/dev/null; \
		$(warm_dc) exec -T db-test sh -c "echo $$migrations > /tmp/migrations"; \
	fi; \
	$(warm_dc) exec -T valkey-test valkey-cli FLUSHALL >/dev/null; \
	set +e; \
	docker exec -e PYTEST_ARGS="$(PYTEST_ARGS)" $(warm_runner) \
		sh -c 'python -m scripts.check_test_environment && pytest --no-cov $$PYTEST_ARGS'; \
	status=$$?; echo "PYTEST_EXIT=$$status"; exit $$status

backend-test-changed:  ## Fast feedback on the warm stack: the mirror tests of every changed src/scripts module plus every changed test module (the whole suite when shared test infrastructure or a migration changed). The gate stays backend-test.
	@targets=$$($(mirror_cmd)); \
	if [ -z "$$targets" ]; then echo "no changed backend module has a mirror test"; exit 0; fi; \
	echo "mirror tests: $$targets"; \
	$(MAKE) --no-print-directory backend-test-warm PYTEST_ARGS="$$targets"

backend-test-warm-down:  ## Remove the kept-warm test stack
	@docker rm -f $(warm_runner) >/dev/null 2>&1 || true
	$(warm_dc) down -v --remove-orphans

backend-purge-test:  ## Tear down test stack + remove its images
	$(dc) -f compose.test.yml down -v --rmi all

e2e-identity:  ## Browser E2E for invite/session/offboarding recovery. Local stack + seed; excluded from CI.
	@set -e; \
	export DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/alloya"; \
	export REDIS_URL="redis://localhost:6379/0"; \
	trap 'identity_status=$$?; uv run --directory backend python -m tests.manual.identity_e2e_fixture cleanup || { cleanup_status=$$?; [ "$$identity_status" -ne 0 ] || identity_status=$$cleanup_status; }; exit $$identity_status' EXIT; \
	trap 'exit 130' INT; trap 'exit 143' TERM; \
	fixture_output=$$(uv run --directory backend python -m tests.manual.identity_e2e_fixture setup); \
	fixture=$$(printf '%s\n' "$$fixture_output" | tail -n 1); \
	IDENTITY_E2E_FIXTURE="$$fixture" npm --prefix frontend run e2e:identity

manual:  ## Run a manual harness: make manual M=check_web_call [ARGS="..."] — see backend/tests/manual/README.md
	@test -n "$(M)" || { echo 'Set M=<harness>. Harnesses, costs and prerequisites: backend/tests/manual/README.md'; exit 2; }
	uv run --directory backend dotenv -f "$(CURDIR)/.env" run --no-override -- python -u -m tests.manual.$(M) $(ARGS)

VITALS_HANDLER_CASES = qualification qualification_pressure no_booking callback callback_question

vitals:  ## Native voice vitals: extractor, outcome gate and 2 live capture calls (REAL spend; Gemini Live caller by default)
ifdef VITALS_REFERENCE
	@uv run --directory backend dotenv -f "$(CURDIR)/.env" run --no-override -- python -c \
	  'import sys; from pathlib import Path; from tests.manual._cascade_bank import HANDLER_CASES, retained_handler_clips; retained_handler_clips(Path(sys.argv[1]), [case for case in HANDLER_CASES if case.name in sys.argv[2:]])' \
	  "$(abspath $(VITALS_REFERENCE))" $(VITALS_HANDLER_CASES)
endif
	@red=""; \
	echo "── 1/3 callback extractor (real agent model) ──"; \
	uv run --directory backend dotenv -f "$(CURDIR)/.env" run --no-override -- python -u -m tests.manual.probe_callback_extract || red="$$red extractor"; \
	echo "── 2/3 native cascade customer outcomes ──"; \
	if mkdir -p backend/output && artifact=$$(mktemp -d "$(CURDIR)/backend/output/vitals.XXXXXX"); then \
		echo "Native evidence: $$artifact/bank"; \
		DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/alloya" \
		REDIS_URL="redis://localhost:6379/0" \
		uv run --directory backend dotenv -f "$(CURDIR)/.env" run --no-override -- python -u -m tests.manual.probe_speechkit_matrix \
		  --lane handler-chain --handler-arms cascade --handler-cases $(VITALS_HANDLER_CASES) \
		  --repeats 1 $(if $(VITALS_REFERENCE),--reference "$(abspath $(VITALS_REFERENCE))") --output "$$artifact/bank" || red="$$red native-outcomes"; \
	else echo "Native evidence directory could not be created"; red="$$red native-outcomes"; fi; \
	echo "── 3/3 data capture over a live /web-call ──"; \
	DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/alloya" \
	REDIS_URL="redis://localhost:6379/0" \
	uv run --directory backend dotenv -f "$(CURDIR)/.env" run --no-override -- python -u -m tests.manual.check_data_capture $(if $(CALLER),--caller "$(CALLER)") --only phone-plain time-tomorrow-afternoon --repeat 1 || red="$$red capture"; \
	if [ -z "$$red" ]; then echo "── vitals GREEN ──"; else echo "── vitals RED:$$red ──"; exit 1; fi

canary-kb:  ## Nightly-able KB grounding canary: qualifier family over real voice calls (REAL Yandex spend ~30 calls)
	@DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/alloya" \
	REDIS_URL="redis://localhost:6379/0" \
	uv run --directory backend dotenv -f "$(CURDIR)/.env" run --no-override -- python -u -m tests.manual.check_kb_depth --family qualifier --arms filesearch --repeats 10


E2E_LIVE_FILE = $(if $(E2E_LIVE),-f compose.e2e-live.yml,)
e2e-telephony e2e-core e2e-all: E2E_CARRIER_FILE = -f compose.e2e-carrier.yml
E2E_BUILD ?= --build
E2E_UP = E2E_STACK=$(e2e_project) HOST_UID=$$(id -u) HOST_GID=$$(id -g) $(dc) -p $(e2e_project) -f compose.test.yml $(E2E_LIVE_FILE) $(E2E_CARRIER_FILE) --profile e2e up $(E2E_BUILD) \
	--attach-dependencies --abort-on-container-exit --exit-code-from e2e-runner e2e-runner
define e2e-run
trap 'status=$$?; $(dc) -p $(e2e_project) -f compose.test.yml $(E2E_LIVE_FILE) $(E2E_CARRIER_FILE) --profile e2e down -v >/dev/null 2>&1; rm -rf backend/output/e2e/$(e2e_project); [ $$status -eq 0 ] && rm -f $(e2e_log); exit $$status' EXIT; \
trap 'exit 130' INT; trap 'exit 143' TERM; \
started=$$(date +%s); \
if [ -n "$(E2E_QUIET)" ]; then $(E2E_UP) > $(e2e_log) 2>&1; else $(E2E_UP) 2>&1 | tee $(e2e_log); fi; \
verdict=$$(grep -oE '=+ [0-9]+ (passed|failed|error)[^=]* =+' $(e2e_log) | tail -1 | tr -d '='); \
if grep -q 'PYTEST_EXIT=0' $(e2e_log); then status=0; echo "$@ PASSED:$$verdict ($$(( $$(date +%s) - started )) s)"; else \
	status=1; echo "$@ FAILED:$${verdict:- pytest reported no verdict — the e2e run never started} ($$(( $$(date +%s) - started )) s), log kept at $(e2e_log)"; \
	grep -E '(FAILED|ERROR) tests/' $(e2e_log) | sed 's/^[^|]*| //' | sort -u; fi; \
exit $$status
endef

e2e-telephony:  ## Full telephony e2e: real backend+dispatcher+livekit, fake Yandex only (no PSTN/Exolve). Needs Docker.
	$(e2e-run)

e2e-handoff:  ## Team-handoff e2e: manual speech → timely routing → specialist configuration → idle check-in. Needs Docker.
	export E2E_SELECT="e2e and handoff"; $(e2e-run)

e2e-recording:  ## Recording e2e on its OWN stack: full ~31s call → mp3 → S3 → billed duration. Needs Docker.
	export E2E_SELECT="e2e and recording"; $(e2e-run)

e2e-kb-grounding: E2E_LIVE_FILE = -f compose.e2e-live.yml
e2e-kb-grounding:  ## KB answer quality on the TELEPHONY leg against REAL Yandex (real spend). Needs Docker + .env creds.
	export E2E_SELECT="e2e and kbgrounding"; $(e2e-run)

e2e-noisebank: E2E_LIVE_FILE = -f compose.e2e-live.yml
e2e-noisebank:  ## Noise bank on the TELEPHONY leg: DEMAND beds + bystander lines through livekit-sip into the real bridge, REAL Yandex (real spend ~14 calls). Needs Docker + .env creds.
	export E2E_SELECT="e2e and noisebank"; $(e2e-run)

BENCHMARK_SUITE ?= v2
BENCHMARK_CASES ?=
BENCHMARK_REPEATS ?= 20
BENCHMARK_SHARDS ?= 2
BENCHMARK_ARMS ?= alloya
BENCHMARK_DISPATCHER_alloya = src.handlers.call_helpers.telephony.livekit_dispatcher:create_app
BENCHMARK_DISPATCHER_alice_answers = $(BENCHMARK_DISPATCHER_alloya)
BENCHMARK_BACKEND_alloya = src.main:app
BENCHMARK_BACKEND_alice_answers = tests.e2e.benchmark_backends:alice_answers_app
benchmark_stacks = $(foreach arm,$(BENCHMARK_ARMS),$(foreach shard,$(shell seq 0 $$(($(BENCHMARK_SHARDS) - 1))),e2e-benchmark-stack-$(arm).$(shard)))
benchmark_arm = $(word 1,$(subst ., ,$*))
benchmark_shard = $(word 2,$(subst ., ,$*))

e2e-benchmark:  ## Native telephony noise bank against REAL Yandex (spend): BENCHMARK_ARMS=alloya or alice_answers; BENCHMARK_REPEATS=20, BENCHMARK_SHARDS=2, BENCHMARK_SUITE=v2; BENCHMARK_CASES narrows cases; reports in backend/output/benchmark-<id>
	@$(foreach arm,$(BENCHMARK_ARMS),test -n "$(BENCHMARK_DISPATCHER_$(arm))" -a -n "$(BENCHMARK_BACKEND_$(arm))" || { echo "Unknown benchmark arm $(arm): define BENCHMARK_DISPATCHER_$(arm) and BENCHMARK_BACKEND_$(arm)"; exit 2; };)
	@id=$$(date +%Y%m%d-%H%M%S)-$$$$; started=$$(date +%s); status=0; \
	(cd backend && uv run python -m tests.manual.noise_bank.benchmark_report output/benchmark-$$id --plan "$(BENCHMARK_SUITE)" \
	    --arms "$(BENCHMARK_ARMS)" --repeats "$(BENCHMARK_REPEATS)" --shards "$(BENCHMARK_SHARDS)" --cases "$(BENCHMARK_CASES)" \
	    --eou-model-path "$(or $(E2E_EOU_MODEL_PATH),/usr/local/share/alloya/smart-turn-v3.2.onnx)" \
	    --speech-gate-model-path /usr/local/share/alloya/silero-vad.onnx) || exit $$?; \
	HOST_UID=$$(id -u) HOST_GID=$$(id -g) $(dc) -f compose.test.yml --profile e2e build -q || status=$$?; \
	if test $$status = 0; then \
	  $(MAKE) -s --no-print-directory -k -j$(words $(benchmark_stacks)) $(benchmark_stacks) BENCHMARK_ID=$$id E2E_BUILD=--no-build E2E_QUIET=1 || status=$$?; \
	fi; \
	(cd backend && uv run python -m tests.manual.noise_bank.benchmark_report output/benchmark-$$id) || status=$$?; \
	echo "benchmark $$id finished in $$(( $$(date +%s) - started )) s"; exit $$status

e2e-benchmark-stack-%: E2E_LIVE_FILE = -f compose.e2e-live.yml
e2e-benchmark-stack-%:
	@test -n "$(BENCHMARK_ID)" || { echo 'Run make e2e-benchmark'; exit 2; }
	NOISE_BANK_ARM=$(benchmark_arm) \
	NOISE_BANK_SUITE=$(BENCHMARK_SUITE) \
	NOISE_BANK_CASES=$(BENCHMARK_CASES) \
	NOISE_BANK_FIRST_REPEAT=$(shell echo $$(($(benchmark_shard) * $(BENCHMARK_REPEATS) / $(BENCHMARK_SHARDS)))) \
	NOISE_BANK_REPEATS=$(shell echo $$(($(BENCHMARK_REPEATS) / $(BENCHMARK_SHARDS)))) \
	NOISE_BANK_OUTPUT=benchmark-$(BENCHMARK_ID)/$(benchmark_arm)/shard-$(benchmark_shard) \
	E2E_DISPATCHER_APP=$(BENCHMARK_DISPATCHER_$(benchmark_arm)) \
	E2E_BACKEND_APP=$(BENCHMARK_BACKEND_$(benchmark_arm)) \
	export E2E_SELECT="e2e and noisebank"; $(e2e-run)

e2e-concurrency: E2E_LIVE_FILE = -f compose.e2e-live.yml
e2e-concurrency:  ## Load probe: CALL_CONCURRENCY simultaneous inbound calls; finds where the media edge sheds calls. Needs real Yandex creds in ./.env.
	export E2E_SELECT="e2e and concurrency"; $(e2e-run)

e2e-transfer:  ## Probe LiveKit teardown on a transferred SIP leg: does delete_room drop the bridged call? Needs Docker.
	export E2E_SELECT="e2e and transfer"; $(e2e-run)

e2e-medialoss:  ## Kill the media bridge under a live caller: the call must record MEDIA_LOST, not a hangup. Needs Docker.
	export E2E_SELECT="e2e and medialoss"; $(e2e-run)

e2e-escalate:  ## Real inbound call escalated to a human: nothing hangs up, the operator leg is recorded. Needs Docker.
	export E2E_SELECT="e2e and escalate"; $(e2e-run)

e2e-reroute:  ## Two-turn caller tape: routes once, then a waiting caller must NOT be routed again. Needs Docker.
	export E2E_SELECT="e2e and reroute"; $(e2e-run)

e2e-write:  ## Write-safety e2e: real writes hit a real (fake) vendor over TLS — dedupe, cap, read-back, unknown outcome.
	export E2E_SELECT="e2e and write"; $(e2e-run)

e2e-stall:  ## Stalled-provider e2e: caller speaks, model answers nothing → watchdog re-drives, reconnects, then ends.
	export E2E_SELECT="e2e and stall"; $(e2e-run)

e2e-barge:  ## Barge-in e2e: caller interrupts a streaming answer; the transcript must record it as CUT.
	export E2E_SELECT="e2e and barge"; $(e2e-run)

e2e-live:  ## Live-event conformance: a REAL inbound call watched on the dashboard socket — proves Мониторинг is fed. Set RECORD_LIVE_TAPE=1 to re-record the tape the frontend replays.
	export E2E_SELECT="e2e and liveevents"; $(e2e-run)

e2e-webstall:  ## Web-leg stall e2e: drives the real /web-call socket against a provider that answers nothing.
	export E2E_SELECT="e2e and webstall"; $(e2e-run)

e2e-kbrace:  ## Knowledge race e2e: the provider narrates a search instead of answering; the caller must hear the KB answer within the dead-air budget.
	export E2E_SELECT="e2e and kbrace"; $(e2e-run)

e2e-webturns:  ## Web-leg conversation on real decoded caller audio: a wordless commit during our answer earns no second answer. One caller utterance, one answer — what e2e-monologue proves on the carrier leg, and nothing proved on web until a live call answered twice.
	export E2E_SELECT="e2e and webturns"; $(e2e-run)

e2e-webbarge:  ## Web-leg barge-in over an INJECTED clip on the shipped manual engine: the caller's voice must stop our check-in within a second.
	export E2E_SELECT="e2e and webbarge"; $(e2e-run)

e2e-playback:  ## Playback-clock e2e: a LONG answer must not trip the idle check-in while the carrier is still playing it.
	export E2E_SELECT="e2e and playback"; $(e2e-run)

e2e-core:  ## Telephony, media loss, transfer, write, chain and recording journeys on ONE stack.
	export E2E_SELECT="e2e and ($(E2E_CORE_MARKERS))"; $(e2e-run)

e2e-faults:  ## Native provider-fault journeys on one stack: stalled/failed generation, empty completion, interrupted playback and scoped tool execution.
	export E2E_SELECT="e2e and ($(E2E_FAULTS_MARKERS))"; $(e2e-run)

e2e-journeys:  ## Handoff, escalation, reroute, live events, manual-turn and web-leg journeys on ONE stack: each test shapes the fake provider, classifier and SpeechKit per call.
	export E2E_SELECT="e2e and ($(E2E_JOURNEYS_MARKERS))"; $(e2e-run)

e2e-carrier:  ## Carrier-leg audio journeys on ONE stack (echo, talk-over, monologue, reply echo); each test shapes the fakes per call.
	export E2E_SELECT="e2e and ($(E2E_ECHO_MARKERS) or $(E2E_MONOLOGUE_MARKERS))"; $(e2e-run)

e2e-carrier-echo:  ## Carrier-leg echo, talk-over and reply-echo journeys on one stack (the matrix's half of e2e-carrier).
	export E2E_SELECT="e2e and ($(E2E_ECHO_MARKERS))"; $(e2e-run)

e2e-carrier-monologue:  ## Carrier-leg monologue and directed-clip journeys on one stack (the matrix's other half of e2e-carrier).
	export E2E_SELECT="e2e and ($(E2E_MONOLOGUE_MARKERS))"; $(e2e-run)

e2e-clean:  ## Remove any orphaned test/e2e stacks (a SIGKILL cannot run the teardown trap).
	@for p in $$($(dc) ls -aq | grep -E '^alloya-(e2e|test)-' || true); do \
		echo "removing $$p"; $(dc) -p $$p -f compose.test.yml $(E2E_LIVE_FILE) $(E2E_CARRIER_FILE) --profile e2e down -v --remove-orphans; done
	@rm -rf backend/output/e2e
	@echo "no orphaned alloya test stacks remain"

e2e-all:  ## Every fake-provider e2e suite on ONE stack, sequentially; use when the machine cannot host the matrix's concurrent stacks.
	export E2E_SELECT="$(E2E_MATRIX_SELECT)"; $(e2e-run)

e2e-matrix:  ## The pre-release gate: E2E_MATRIX_STACKS run CONCURRENTLY, one compose project and one output dir each; each prints one verdict line and a failed stack keeps its log.
	@HOST_UID=$$(id -u) HOST_GID=$$(id -g) $(dc) -f compose.test.yml --profile e2e build -q
	@started=$$(date +%s); \
	if $(MAKE) -s --no-print-directory -k -j$(words $(E2E_MATRIX_STACKS)) $(E2E_MATRIX_STACKS) E2E_BUILD=--no-build E2E_QUIET=1; \
	then echo "every e2e suite passed ($$(( $$(date +%s) - started )) s)"; \
	else echo "FAILED: the stacks above that report FAILED ($$(( $$(date +%s) - started )) s)" >&2; exit 1; fi

e2e-chain:  ## Tool-chain e2e: one caller turn, lookup -> our follow-up turn -> the write lands at the vendor.
	export E2E_SELECT="e2e and chain"; $(e2e-run)

e2e-manualturn:  ## Manual-turn e2e: real caller audio into the room -> bridge APM -> our endpointer -> commit -> answer.
	export E2E_SELECT="e2e and manualturn"; $(e2e-run)

e2e-echo:  ## Carrier-echo e2e: the caller's line mirrors our check-in back at 6 dB loss and the provider hears our own words; the clip must play through and we must never answer ourselves.
	export E2E_SELECT="e2e and echo"; $(e2e-run)

e2e-echotalk:  ## Carrier talk-over e2e: a caller speaks over our check-in on the echoing line; what they said must still be committed and answered.
	export E2E_SELECT="e2e and echotalk"; $(e2e-run)

e2e-monologue:  ## Monologue e2e: a caller hesitates through a 21 s request on the echoing carrier leg; it must stay ONE turn, be answered once, and we must never talk over them.
	export E2E_SELECT="e2e and monologue"; $(e2e-run)

e2e-replyecho:  ## Reply-echo e2e: the fake model voices its replies on the echoing carrier leg; a silent caller must yield no caller turn and one utterance exactly one — the assistant never answers its own echo.
	export E2E_SELECT="e2e and replyecho"; $(e2e-run)


# === Frontend ===

frontend-install:  ## npm install (lockfile may update)
	cd frontend && npm install

frontend-ci:  ## npm ci (clean install from lockfile)
	cd frontend && npm ci

frontend-generate:  ## Generate openapi-ts SDK from frontend/openapi.json
	cd frontend && npm run generate:api

frontend-relock:  ## Regenerate package-lock.json inside a clean Node container
	cd frontend && docker run --rm -v "$$PWD":/app -w /app node:26.13.1-alpine npm install --package-lock-only

frontend-dev:  ## Vite dev server
	cd frontend && npm run dev

frontend-build: frontend-generate  ## Production frontend build + bundle budgets
	cd frontend && npm run build:prepared
	cd frontend && npm run bundle:budget

frontend-check: frontend-generate  ## svelte-check (TS + Svelte diagnostics)
	cd frontend && npm run check:prepared

frontend-lint: frontend-generate  ## eslint + prettier --check
	cd frontend && npm run lint:prepared && npm run format:check

frontend-format:  ## prettier --write
	cd frontend && npm run format

verify-sync:  ## Prove transcript↔audio sync against a real recording (needs the dev stack up)
	cd frontend && npm run verify-sync

frontend-test: frontend-generate  ## vitest with coverage
	cd frontend && npm run test:prepared -- --coverage

frontend-tech-debt:  ## Detect duplicated code (jscpd)
	cd frontend && npm run detect-duplicates

# === Stack lifecycle (Docker compose) ===

up:  ## Start dev stack (foreground); rebuilds only changed images
	$(dc) up --build

up-d:  ## Start dev stack (detached); rebuilds only changed images
	$(dc) up -d --build

up-fresh:  ## Force-recreate everything (use after big config changes)
	$(dc) up --build --force-recreate

down:  ## Stop the stack (volumes preserved)
	$(dc) down

logs:  ## Tail backend logs
	$(dc) logs -f backend

logs-frontend:  ## Tail frontend logs
	$(dc) logs -f frontend

shell:  ## Shell into backend container
	$(dc) exec backend bash

db-shell:  ## psql into the alloya database
	$(dc) exec db psql -U postgres alloya

# === Database (alembic) ===

migrate-state:  ## Show current alembic head
	$(dc) exec backend alembic current

migrate-check:  ## Verify no pending model changes vs. migrations
	$(dc) exec backend alembic check

migrate-gen:  ## Generate migration. Usage: make migrate-gen desc="add foo"
	$(dc) exec backend alembic revision --autogenerate -m "$(desc)"

migrate-run:  ## Apply pending migrations
	$(dc) exec backend alembic upgrade head

compensation-report:  ## Share of turns carried by a provider workaround (ARGS=<docker --since window>)
	python3 backend/scripts/compensation_report.py $(or $(ARGS),30m)

simulate:  ## Seeded deterministic simulation of the voice engine on every core, no spend (ARGS="--seeds 10000 --legs web,telephony --start 0"); failing calls land in backend/output/simulation as replayable turn tapes
	cd backend && uv run dotenv -f ../.env.test run -- python -m tests.manual.simulate_calls $(ARGS)

scan-tapes:  ## Scan recent calls' turn tapes for engine anomalies and tripwires in the running stack (ARGS="--hours 24", or ARGS="--call <id>" to print one call's record)
	$(dc) exec -T backend python -m scripts.scan_turn_tapes $(ARGS)

tape-fixture:  ## Turn a call record (scan-tapes --call, a simulated failure, a web call_ended tape) into a redacted anomaly fixture proven faithful by replay (SOURCE=<record.json> NAME=<short-name>)
	@test -n "$(SOURCE)" -a -n "$(NAME)" || { echo 'Set SOURCE=<record.json> NAME=<short-name>'; exit 2; }
	cd backend && uv run python -m tests.manual.tape_to_fixture $(abspath $(SOURCE)) --name $(NAME)

autopilot-draft:  ## Draft a fix for an anomaly fixture with headless Claude Code in a fresh worktree and branch; it never commits, you review (FIXTURE=backend/tests/handlers/call_helpers/fixtures/tapes/anomaly-<name>.json)
	@test -n "$(FIXTURE)" || { echo 'Set FIXTURE=backend/tests/handlers/call_helpers/fixtures/tapes/anomaly-<name>.json'; exit 2; }
	@name=$$(basename $(FIXTURE) .json); tree=../alloya-autopilot-$$name; \
	anomalies=$$(python3 -c 'import json, sys; print(", ".join(json.load(open(sys.argv[1]))["anomalies"]))' $(FIXTURE)); \
	prompt=$$(sed -e "s|{fixture}|$(FIXTURE)|g" -e "s|{name}|$$name|g" -e "s|{anomalies}|$$anomalies|g" backend/tests/manual/autopilot_prompt.md); \
	git worktree add -b autopilot/$$name $$tree HEAD && cp $(FIXTURE) $$tree/$(FIXTURE) && \
	cd $$tree && claude -p "$$prompt" --permission-mode acceptEdits --allowedTools "Bash(make *) Bash(git diff*) Bash(git status*) Read Edit Write Grep Glob"

manual-measured:  ## Run a harness IN the stack and report its compensation rate (window bound to this run)
	@test -n "$(M)" || { echo 'Set M=<harness>'; exit 2; }
	@start=$$(date -u +%Y-%m-%dT%H:%M:%SZ); \
	$(dc) exec -T backend python -u -m tests.manual.$(M) $(ARGS); \
	echo; python3 backend/scripts/compensation_report.py $$start

seed:  ## Seed demo data into the running stack
	$(dc) exec backend python -m scripts.seed

record-refund:  ## Record a completed bank refund — ARGS="--provider tochka_business --provider-txn X --refund-id R --amount N"
	$(dc) exec backend python -m scripts.record_refund $(ARGS)

openapi_export = cd backend && uv run python -m scripts.export_openapi

generate-api:  ## Export OpenAPI spec to frontend/openapi.json
	@$(openapi_export) > ../frontend/openapi.json

check-api:  ## Fail if frontend/openapi.json is stale — run 'make generate-api' and commit it
	@$(openapi_export) | diff -u ../frontend/openapi.json -

# === Cleanup ===

purge-app:  ## Stop dev stack + remove its images and volumes
	$(dc) down -v --rmi all

purge-all: purge-app backend-purge-test  ## Nuclear: dev + test stacks

# === Kubernetes (Docker Desktop, local-only) ===

helm_release = alloya
helm_ns      = alloya-local
kind_node    = desktop-control-plane
local_sha    := $(shell git rev-parse --short HEAD 2>/dev/null)$(shell git diff --quiet 2>/dev/null || echo -dirty)
helm_args_local = \
	-f helm/values.yaml \
	--set backend.image.repository=alloya-backend \
	--set backend.image.tag=$(local_sha) \
	--set frontend.image.repository=alloya-frontend \
	--set frontend.image.tag=$(local_sha) \
	--set config.environment=dev \
	--set config.debug=true \
	--set config.emailEnabled=false \
	--set config.domain=alloya.local \
	--set-string 'config.allowedOrigins=["http://alloya.local"]' \
	--set traefik.ingressRoute.enabled=true \
	--set traefik.ingressRoute.host=alloya.local \
	--set traefik.ingressRoute.tls.enabled=false \
	--set postgres.enabled=true \
	--set valkey.enabled=true \
	--set storage.enabled=true \
	--set storage.publicHost=storage.alloya.local \
	--set secrets.postgresUser=alloya \
	--set secrets.postgresPassword=alloya-local-password \
	--set secrets.postgresDb=alloya \
	--set secrets.storageAccessKey=alloya-local \
	--set secrets.storageSecretKey=alloya-local-secret \
	--set secrets.storageBucket=alloya-local \
	--set secrets.secretKey=I_5vIfJVOGv-I23Vac74aW2vDovIkOZ5OBpUjTIdWic \
	--set secrets.internalApiKey=-ybvc0tb7wEHP9Hsa-Pw_7uB-Me1Hxhs4tBNS1m37ZM \
	--set secrets.integrationEncryptionKeyV1=Jl74bhX_ifwF34V36T-8TC6FkohV44pOq5S1-vOOSis \
	--set secrets.selectelApiKey=local-placeholder \
	--set secrets.yandexApiKey=local-placeholder \
	--set secrets.yandexFolderId=local-placeholder

k8s-prereqs:  ## Install Traefik (one-time per dev machine)
	helm repo add traefik https://traefik.github.io/charts || true
	helm upgrade --install traefik traefik/traefik \
		-n traefik-system --create-namespace --wait --timeout 2m
	@echo ""
	@echo "Add to /etc/hosts (one time):"
	@echo "    127.0.0.1 alloya.local storage.alloya.local"

k8s-build:  ## Build local backend + frontend images for k8s
	docker build -t alloya-backend:$(local_sha) ./backend
	docker build -t alloya-frontend:$(local_sha) ./frontend

k8s-load: k8s-build  ## Push host-built images into the k8s control-plane containerd
	docker save alloya-backend:$(local_sha) | docker exec -i $(kind_node) ctr -n k8s.io images import -
	docker save alloya-frontend:$(local_sha) | docker exec -i $(kind_node) ctr -n k8s.io images import -

k8s-up: k8s-load  ## Deploy/upgrade the chart into local k8s
	helm upgrade --install $(helm_release) ./helm $(helm_args_local) \
		-n $(helm_ns) --create-namespace --wait=watcher --wait-for-jobs --timeout 5m
	@echo ""
	@echo "Chart is up. Open http://alloya.local/ in your browser."
	@echo "(If you see ``DNS_PROBE_FINISHED_NXDOMAIN``, run ``make k8s-prereqs`` first.)"

k8s-down:  ## Uninstall the chart and delete its namespace
	helm uninstall $(helm_release) -n $(helm_ns) --ignore-not-found
	kubectl delete namespace $(helm_ns) --wait=false --ignore-not-found

k8s-logs:  ## Tail backend pod logs
	kubectl -n $(helm_ns) logs -f deployment/$(helm_release)-backend

k8s-logs-worker:  ## Tail taskiq-worker pod logs
	kubectl -n $(helm_ns) logs -f deployment/$(helm_release)-taskiq-worker

k8s-ps:  ## List pods in the local k8s namespace
	kubectl -n $(helm_ns) get pods

helm-render-prod:  ## Render the chart the way prod deploys it, with placeholder secrets (the CI security scan reads this)
	@sed 's/: ""$$/: "scan-placeholder"/' helm/secrets-prod.example.yaml \
		| helm template $(helm_release) ./helm -f helm/values.yaml -f helm/values-prod.yaml -f - \
			--set backend.image.tag=scan --set frontend.image.tag=scan

k8s-template:  ## Render the chart locally (no install) for inspection
	helm template $(helm_release) ./helm $(helm_args_local)
