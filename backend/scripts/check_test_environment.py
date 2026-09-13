import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values

APP_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
TEST_ENVIRONMENT_PATTERNS = {
    "ENVIRONMENT": r"test",
    "DATABASE_URL": r"(?:postgresql\+asyncpg|postgresql|postgres)://(?:[^/@?#\s]+@)?db-test:5432/alloya_test",
    "REDIS_URL": r"redis://(?:[^/@?#\s]+@)?valkey-test:6379/(?:[0-9]|1[0-5])",
    "STORAGE_ENDPOINT": r"http://storage-test:9000/?",
    "STORAGE_BUCKET": r"alloya-test",
}
OPTIONAL_TEST_ENVIRONMENT_PATTERNS = {
    "DATABASE_HOST": r"db-test",
    "DATABASE_PORT": r"5432",
    "DATABASE_SSL": r"",
    "STORAGE_PUBLIC_ENDPOINT": r"(?:http://storage-test:9000/?)?",
}


class UnsafeTestEnvironment(RuntimeError):
    pass


def effective_environment(env_file: Path, environ: Mapping[str, str]) -> dict[str, str | None]:
    values = {key.upper(): value for key, value in dotenv_values(env_file).items()}
    values.update((key.upper(), value) for key, value in environ.items())
    return values


def check_test_environment(values: Mapping[str, str | None]) -> None:
    values = {key.upper(): value for key, value in values.items()}
    patterns = TEST_ENVIRONMENT_PATTERNS | {
        key: pattern for key, pattern in OPTIONAL_TEST_ENVIRONMENT_PATTERNS.items() if key in values
    }
    invalid = [key for key, pattern in patterns.items() if re.fullmatch(pattern, values.get(key) or "") is None]
    if invalid:
        raise UnsafeTestEnvironment(
            "Test isolation guard refused configuration: "
            + ", ".join(invalid)
            + ". Use the isolated services and .env.test from compose.test.yml; endpoint values are omitted."
        )


def require_test_environment() -> None:
    check_test_environment(effective_environment(APP_ENV_FILE, os.environ))
    if "src.config" in sys.modules:
        config = getattr(sys.modules["src.config"], "CONFIG", None)
        check_test_environment(
            {
                key: getattr(config, key, None)
                for key in TEST_ENVIRONMENT_PATTERNS | OPTIONAL_TEST_ENVIRONMENT_PATTERNS
                if key in TEST_ENVIRONMENT_PATTERNS or hasattr(config, key)
            }
        )


if __name__ == "__main__":
    try:
        require_test_environment()
    except UnsafeTestEnvironment as error:
        print(error, file=sys.stderr)
        raise SystemExit(2) from None
