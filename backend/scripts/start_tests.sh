#!/bin/bash
set -e

python -m scripts.check_test_environment

echo "Waiting for test database to be ready..."
./scripts/wait-for-it.sh db-test:5432 -s -t 60 --strict -- echo "Database is ready"

echo "Running database migrations..."
alembic upgrade head

echo "Checking for model<->migration drift..."
alembic check

echo "Running tests..."
set +e
pytest ${PYTEST_ARGS:-}
pytest_status=$?
set -e
echo "PYTEST_EXIT=${pytest_status}"
exit ${pytest_status}
