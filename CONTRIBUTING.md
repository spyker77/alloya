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
make backend-lint        # ruff format check + ruff check
make backend-fix         # ruff format + ruff check --fix
make backend-test        # backend pytest via compose.test.yml

make frontend-lint       # eslint + prettier --check
make frontend-format     # prettier --write
make frontend-check      # svelte-check
make frontend-test       # vitest with coverage
make frontend-build      # production frontend build
make frontend-generate   # regenerate openapi-ts SDK from frontend/openapi.json
```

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
