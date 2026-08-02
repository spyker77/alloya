#!/bin/bash
#
# Telephony e2e bootstrap: wait for db, migrate, run ONLY the e2e-marked tests serially.
# `-o addopts=""` drops the suite's default `-n=auto`/`-m=not e2e`/coverage-gate (a 1-2 test run can't
# reach --cov-fail-under=80); we then re-select with `-m e2e`. Serial by design (single fixed-port SIP stack).
#
set -e

echo "Waiting for test database to be ready..."
./scripts/wait-for-it.sh ${DATABASE_HOST:-db-test}:${DATABASE_PORT:-5432} -s -t 60 --strict -- echo "Database is ready"

echo "Running database migrations..."
alembic upgrade head

# No default here on purpose: compose.test.yml owns it. A fallback would be dead code that silently diverges —
# it already did, and the selection it lost quietly ran a test the default run must not run.
: "${E2E_SELECT:?must be set — compose.test.yml owns the default}"

echo "Running telephony e2e tests (${E2E_SELECT})..."
# log_cli: these runs are serial and few, and the interesting output (measurements, the app's own reasoning) is
# otherwise captured and lost on PASS — which is exactly when a measurement matters.
set +e
pytest tests/e2e -m "${E2E_SELECT}" -o addopts="" -o log_cli=true -o log_cli_level=INFO -p no:cacheprovider -v
pytest_status=$?
set -e
echo "PYTEST_EXIT=${pytest_status}"
exit ${pytest_status}
