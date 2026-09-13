import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from scripts.check_test_environment import (
    UnsafeTestEnvironment,
    check_test_environment,
    effective_environment,
    require_test_environment,
)

BACKEND = Path(__file__).resolve().parents[1]
SAFE_ENVIRONMENT = {
    "ENVIRONMENT": "test",
    "DATABASE_URL": "postgresql+asyncpg://postgres:test-password@db-test:5432/alloya_test",
    "DATABASE_HOST": "db-test",
    "DATABASE_PORT": "5432",
    "DATABASE_SSL": "",
    "REDIS_URL": "redis://valkey-test:6379/0",
    "STORAGE_ENDPOINT": "http://storage-test:9000",
    "STORAGE_BUCKET": "alloya-test",
    "STORAGE_PUBLIC_ENDPOINT": "",
}
UNSAFE_OVERRIDES = [
    ("ENVIRONMENT", "dev"),
    ("ENVIRONMENT", "production"),
    ("ENVIRONMENT", ""),
    ("DATABASE_URL", "postgresql+asyncpg://postgres:private-secret@db:5432/alloya"),
    ("DATABASE_URL", "postgresql+asyncpg://postgres:private-secret@localhost:5432/alloya_test"),
    ("DATABASE_URL", "postgresql+asyncpg://postgres:private-secret@db-test:5432/alloya"),
    ("DATABASE_URL", "postgresql+asyncpg://postgres:private-secret@db-test:5433/alloya_test"),
    ("DATABASE_URL", "postgresql+asyncpg://postgres:private-secret@db-test.example.com:5432/alloya_test"),
    ("DATABASE_URL", "postgresql+asyncpg://postgres:private-secret@db-test:5432/alloya_test?host=production"),
    ("DATABASE_URL", "postgresql+asyncpg://postgres:private-secret@db-test:5432/alloya_test#production"),
    ("DATABASE_URL", "postgresql+asyncpg://postgres:private-secret@db-test:5432/alloya_test\n"),
    ("DATABASE_HOST", "db"),
    ("DATABASE_PORT", "5433"),
    ("DATABASE_SSL", "require"),
    ("REDIS_URL", "redis://redis:6379/0"),
    ("REDIS_URL", "redis://127.0.0.1:6379/15"),
    ("REDIS_URL", "redis://valkey-test:6380/0"),
    ("REDIS_URL", "redis://valkey-test:6379/0?host=production"),
    ("REDIS_URL", "redis://valkey-test:6379/0?db=1"),
    ("REDIS_URL", "redis://valkey-test:6379/16"),
    ("REDIS_URL", "redis://valkey-test:6379/0/extra"),
    ("STORAGE_ENDPOINT", "http://storage:9000"),
    ("STORAGE_ENDPOINT", "http://localhost:9000"),
    ("STORAGE_ENDPOINT", "https://storage.yandexcloud.net"),
    ("STORAGE_ENDPOINT", "http://storage-test:9001"),
    ("STORAGE_ENDPOINT", "http://storage-test:9000@production:9000"),
    ("STORAGE_ENDPOINT", "http://storage-test:9000/production"),
    ("STORAGE_ENDPOINT", "http://storage-test:9000?endpoint=production"),
    ("STORAGE_BUCKET", "alloya"),
    ("STORAGE_BUCKET", "some-other-test-bucket"),
    ("STORAGE_PUBLIC_ENDPOINT", "https://storage.yandexcloud.net"),
]
BOOTSTRAP_OVERRIDES = (
    {},
    {"DATABASE_URL": "postgresql+asyncpg://postgres:private-secret@db:5432/alloya"},
)
PYTEST_BOOTSTRAP = """
import sys
from unittest.mock import patch

def audit(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        raise AssertionError('NETWORK_BOUNDARY_REACHED')

sys.addaudithook(audit)
import pytest
from pydantic_settings import BaseSettings

def environment_only(cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings):
    return init_settings, env_settings

class SessionBoundary:
    def pytest_sessionstart(self):
        raise AssertionError('SESSION_START_BOUNDARY_REACHED')

with (
    patch.object(BaseSettings, 'settings_customise_sources', classmethod(environment_only)),
    patch('dotenv.dotenv_values', return_value={}),
):
    raise SystemExit(pytest.main(sys.argv[1:], plugins=[SessionBoundary()]))
"""


def process_environment(values: dict[str, str]) -> dict[str, str]:
    return {
        "PATH": str(Path(sys.executable).parent) + os.pathsep + os.defpath,
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    } | values


class TestEnvironmentGuard(TestCase):
    def test_safe_configuration_and_supported_variants_do_not_connect(self):
        with (
            patch("socket.socket.connect", side_effect=AssertionError("unexpected connection")) as connect,
            patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS lookup")) as resolve,
        ):
            check_test_environment(SAFE_ENVIRONMENT)
            for scheme in ("postgres", "postgresql", "postgresql+asyncpg"):
                for redis_db in range(16):
                    check_test_environment(
                        SAFE_ENVIRONMENT
                        | {
                            "DATABASE_URL": f"{scheme}://postgres:test-password@db-test:5432/alloya_test",
                            "REDIS_URL": f"redis://:test-password@valkey-test:6379/{redis_db}",
                            "STORAGE_ENDPOINT": "http://storage-test:9000/",
                            "STORAGE_PUBLIC_ENDPOINT": "http://storage-test:9000",
                        }
                    )
            connect.assert_not_called()
            resolve.assert_not_called()

    def test_each_mixed_or_development_destination_is_rejected_without_connecting(self):
        with (
            patch("socket.socket.connect", side_effect=AssertionError("unexpected connection")),
            patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS lookup")),
        ):
            for key, value in UNSAFE_OVERRIDES:
                with self.subTest(key=key, value=value), self.assertRaises(UnsafeTestEnvironment) as error:
                    check_test_environment(SAFE_ENVIRONMENT | {key: value})
                self.assertIn(key, str(error.exception))
                self.assertNotIn("private-secret", str(error.exception))

    def test_environment_label_alone_and_missing_destinations_are_rejected(self):
        with self.assertRaises(UnsafeTestEnvironment):
            check_test_environment({"ENVIRONMENT": "test"})
        for key in ("ENVIRONMENT", "DATABASE_URL", "REDIS_URL", "STORAGE_ENDPOINT", "STORAGE_BUCKET"):
            for value in (None, ""):
                with self.subTest(key=key, value=value), self.assertRaises(UnsafeTestEnvironment):
                    check_test_environment(SAFE_ENVIRONMENT | {key: value})
            with self.subTest(missing=key), self.assertRaises(UnsafeTestEnvironment):
                check_test_environment({name: value for name, value in SAFE_ENVIRONMENT.items() if name != key})

    def test_dotenv_fallback_and_case_insensitive_process_precedence(self):
        with TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text("\n".join(f"{key.lower()}={value}" for key, value in SAFE_ENVIRONMENT.items()))
            check_test_environment(effective_environment(env_file, {}))
            with self.assertRaisesRegex(UnsafeTestEnvironment, "REDIS_URL"):
                check_test_environment(effective_environment(env_file, {"redis_url": "redis://redis:6379/0"}))
            env_file.write_text("STORAGE_PUBLIC_ENDPOINT=https://storage.yandexcloud.net\n")
            explicit = {key: value for key, value in SAFE_ENVIRONMENT.items() if key != "STORAGE_PUBLIC_ENDPOINT"}
            with self.assertRaisesRegex(UnsafeTestEnvironment, "STORAGE_PUBLIC_ENDPOINT"):
                check_test_environment(effective_environment(env_file, explicit))
            check_test_environment(effective_environment(env_file, SAFE_ENVIRONMENT))

    def test_preloaded_isolated_config_allows_reentry_and_worker_redis_database(self):
        config = SimpleNamespace(
            **{key: value for key, value in SAFE_ENVIRONMENT.items() if key not in ("DATABASE_HOST", "DATABASE_PORT")}
        )
        with (
            patch.dict(sys.modules, {"src.config": SimpleNamespace(CONFIG=config)}),
            patch("scripts.check_test_environment.effective_environment", return_value=SAFE_ENVIRONMENT),
        ):
            require_test_environment()
            config.REDIS_URL = "redis://valkey-test:6379/15"
            require_test_environment()

    def test_preloaded_config_does_not_skip_environment_validation_on_reentry(self):
        config = SimpleNamespace(**SAFE_ENVIRONMENT)
        with (
            patch.dict(sys.modules, {"src.config": SimpleNamespace(CONFIG=config)}),
            patch("scripts.check_test_environment.effective_environment", return_value=SAFE_ENVIRONMENT) as environment,
        ):
            require_test_environment()
            for key, value in UNSAFE_OVERRIDES:
                environment.return_value = SAFE_ENVIRONMENT | {key: value}
                with self.subTest(key=key), self.assertRaisesRegex(UnsafeTestEnvironment, key):
                    require_test_environment()

    def test_safe_environment_cannot_hide_an_unsafe_cached_config(self):
        with patch("scripts.check_test_environment.effective_environment", return_value=SAFE_ENVIRONMENT):
            for key, value in UNSAFE_OVERRIDES:
                config = SimpleNamespace(**(SAFE_ENVIRONMENT | {key: value}))
                with (
                    self.subTest(key=key),
                    patch.dict(sys.modules, {"src.config": SimpleNamespace(CONFIG=config)}),
                    self.assertRaisesRegex(UnsafeTestEnvironment, key),
                ):
                    require_test_environment()

    def test_preloaded_incomplete_config_is_rejected(self):
        with patch("scripts.check_test_environment.effective_environment", return_value=SAFE_ENVIRONMENT):
            for module in (None, SimpleNamespace(), SimpleNamespace(CONFIG=SimpleNamespace(ENVIRONMENT="test"))):
                with (
                    self.subTest(module=module),
                    patch.dict(sys.modules, {"src.config": module}),
                    self.assertRaisesRegex(UnsafeTestEnvironment, "DATABASE_URL"),
                ):
                    require_test_environment()

    def test_direct_pytest_guards_before_collection_and_fixture_execution(self):
        test_environment = {
            "OPENAI_API_KEY": "test-no-network",
            "YANDEX_API_KEY": "test-no-network",
            "YANDEX_FOLDER_ID": "test-folder",
        }
        for target in (Path(__file__).resolve(), BACKEND / "tests/e2e/test_inbound_signalling.py"):
            for overrides in BOOTSTRAP_OVERRIDES:
                with self.subTest(target=target, overrides=overrides):
                    result = subprocess.run(
                        [
                            sys.executable,
                            "-c",
                            PYTEST_BOOTSTRAP,
                            "-c",
                            os.devnull,
                            "--confcutdir",
                            str(BACKEND / "tests"),
                            "--collect-only",
                            str(target),
                        ],
                        cwd=BACKEND,
                        env=process_environment(test_environment | SAFE_ENVIRONMENT | overrides),
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    output = result.stdout + result.stderr
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("NETWORK_BOUNDARY_REACHED", output)
                    self.assertNotIn("private-secret", output)
                    if overrides:
                        self.assertEqual(result.returncode, 4, output)
                        self.assertIn("Test isolation guard refused configuration", output)
                        self.assertNotIn("SESSION_START_BOUNDARY_REACHED", output)
                    else:
                        self.assertIn("SESSION_START_BOUNDARY_REACHED", output)
                        self.assertNotIn("Test isolation guard refused configuration", output)

    def test_scripts_guard_before_waiting_migrating_or_running_pytest(self):
        with TemporaryDirectory() as directory:
            backend = Path(directory) / "backend"
            scripts = backend / "scripts"
            scripts.mkdir(parents=True)
            for name in ("__init__.py", "check_test_environment.py", "start_tests.sh", "start_e2e_tests.sh"):
                shutil.copyfile(BACKEND / "scripts" / name, scripts / name)
            for executable in (scripts / "wait-for-it.sh", backend / "alembic", backend / "pytest"):
                executable.write_text('#!/bin/sh\nprintf "REACHED %s %s\\n" "$0" "$*"\n')
                executable.chmod(0o755)
            for name, expected_commands in (
                ("start_tests.sh", ["wait-for-it.sh", "alembic", "alembic", "pytest"]),
                ("start_e2e_tests.sh", ["wait-for-it.sh", "alembic", "pytest"]),
            ):
                for overrides in BOOTSTRAP_OVERRIDES:
                    with self.subTest(script=name, overrides=overrides):
                        environ = process_environment(SAFE_ENVIRONMENT | overrides | {"E2E_SELECT": "e2e"})
                        environ["PATH"] = str(backend) + os.pathsep + environ["PATH"]
                        result = subprocess.run(
                            ["bash", str(scripts / name)],
                            cwd=backend,
                            env=environ,
                            capture_output=True,
                            text=True,
                            timeout=15,
                        )
                        output = result.stdout + result.stderr
                        self.assertNotIn("private-secret", output)
                        if overrides:
                            self.assertEqual(result.returncode, 2, output)
                            self.assertIn("Test isolation guard refused configuration", output)
                            self.assertNotIn("REACHED", output)
                            self.assertNotIn("PYTEST_EXIT=", output)
                        else:
                            self.assertEqual(result.returncode, 0, output)
                            commands = [
                                Path(line.split()[1]).name
                                for line in output.splitlines()
                                if line.startswith("REACHED ")
                            ]
                            self.assertEqual(commands, expected_commands)
                            self.assertIn("wait-for-it.sh db-test:5432", output)
                            self.assertIn("alembic upgrade head", output)
                            self.assertIn("PYTEST_EXIT=0", output)
