#!/bin/bash
set -e

python -m scripts.check_test_environment
: "${E2E_SELECT:?must be set — compose.test.yml owns the default}"

echo "Waiting for test database to be ready..."
./scripts/wait-for-it.sh db-test:5432 -s -t 60 --strict -- echo "Database is ready"

echo "Running database migrations..."
alembic upgrade head

echo "Running telephony e2e tests (${E2E_SELECT})..."
set +e
pytest tests/e2e -m "${E2E_SELECT}" -o addopts="" -o log_cli=true -o log_cli_level=INFO -p no:cacheprovider -v --durations=25
pytest_status=$?
set -e
echo "PYTEST_EXIT=${pytest_status}"
exit ${pytest_status}
