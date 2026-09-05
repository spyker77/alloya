# Contributing

## Development setup

```bash
make up      # Start the dev stack (foreground)
make seed    # Optional: populate demo data
```

Run `make` (no args) anytime to see all available commands.

## Code quality

Top-level commands run **both** sides; prefixed commands target one side.

```bash
make lint    # backend + frontend lint (ruff + eslint + prettier + svelte-check)
make fix     # auto-fix backend + frontend
make test    # backend + frontend test suites
make all     # everything CI runs (lint + test + frontend build, both sides)
```

Single side:

```bash
make backend-lint        # ruff format --check + ruff check + six backend guards
make backend-fix         # ruff format + ruff check --fix
make backend-test        # backend pytest via compose.test.yml

make frontend-lint       # eslint + prettier --check
make frontend-format     # prettier --write
make frontend-check      # svelte-check
make frontend-test       # vitest with coverage
make frontend-build      # production frontend build
make generate-api        # re-export frontend/openapi.json from the backend
make check-api           # fail if the committed spec is stale (the CI drift gate; no side effects)
make frontend-generate   # regenerate openapi-ts SDK from frontend/openapi.json
```

Every compose-backed target (`backend-test`, every `e2e-*`) tears its stack down from a shell `trap`, so a
Ctrl-C or a timeout cleans up too — a plain sequential teardown is skipped when the shell is killed, and the
stack then sits for hours holding ports and disk. A `kill -9` cannot run a trap; `make e2e-clean` removes any
stack orphaned that way.


`make backend-lint` is more than ruff. After `ruff format --check` and `ruff check` it runs six repo guards, each of
which fails the target on its own:

- `backend/scripts/detect_english_model_strings.py` — English prose in the modules whose strings reach the model
- `backend/scripts/detect_stale_harness_calls.py` — calls in `tests/` and `scripts/` that no longer bind to the
  signature of the `src.` symbol they import
- `backend/scripts/detect_unreachable_module_tail.py` — definitions stranded below `if __name__ == "__main__"`
- `backend/scripts/detect_caller_facing_jargon.py` — jargon in the constants the assistant speaks to a caller
- `backend/scripts/detect_http_error_copy.py` — HTTP error copy raised outside the shared error handlers
- `bash -n deploy/livekit/*.sh` — syntax of the LiveKit deploy scripts

## Making changes

- Keep changes focused and small.
- Add/adjust tests for backend behavior changes.
- If you change an API contract, update the relevant README(s).
- Run `make all` before pushing — CI parity, ~2 minutes.

## Submitting changes

Open a PR with:

- What changed + why
- How to test
- Any migration steps (if applicable)
