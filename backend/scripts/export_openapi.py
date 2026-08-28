# Dump the FastAPI OpenAPI schema to stdout. Used by `make generate-api`.

import json
import os

# Importing the app constructs vendor SDK clients that refuse an empty key; a schema dump makes no request.
SCHEMA_ONLY_CREDENTIALS = {"YANDEX_API_KEY": "openapi-export", "YANDEX_FOLDER_ID": "openapi-export"}

for name, value in SCHEMA_ONLY_CREDENTIALS.items():
    os.environ.setdefault(name, value)

from src.main import app


def main() -> None:
    print(json.dumps(app.openapi(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
