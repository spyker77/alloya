"""Dump the FastAPI OpenAPI schema to stdout without starting the server.

Used by the ``make generate-api`` target to feed a committed ``openapi.json``
into the frontend's hey-api codegen. Importing ``src.main`` triggers the
app construction but not ``lifespan`` (which only runs under uvicorn), so
this is safe to call in CI or any process that can import the app module.
"""

import json

from src.main import app


def main() -> None:
    print(json.dumps(app.openapi(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
