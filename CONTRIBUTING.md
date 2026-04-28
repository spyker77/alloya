# Contributing

## Development setup

Start the stack:

```bash
make up
```

## Code quality

Backend:

```bash
make lint
make fix
make test
```

Frontend:

```bash
make frontend-lint
make frontend-validate
```

## Making changes

- Keep changes focused and small.
- Add/adjust tests for backend behavior changes.
- If you change an API contract, update the relevant README(s).

## Submitting changes

If this repo is hosted on a forge (GitHub/GitLab), open a PR/MR with:

- What changed + why
- How to test
- Any migration steps (if applicable)
