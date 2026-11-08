import json
import os

SCHEMA_ONLY_CREDENTIALS = {
    "YANDEX_API_KEY": "openapi-export",
    "YANDEX_FOLDER_ID": "openapi-export",
    "SELECTEL_API_KEY": "openapi-export",
}

for name, value in SCHEMA_ONLY_CREDENTIALS.items():
    os.environ.setdefault(name, value)

from src.main import app


def main() -> None:
    print(json.dumps(app.openapi(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
