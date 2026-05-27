# Dump the FastAPI OpenAPI schema to stdout. Used by `make generate-api`.

import json

from src.main import app


def main() -> None:
    print(json.dumps(app.openapi(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
