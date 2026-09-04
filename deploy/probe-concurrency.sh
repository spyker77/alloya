#!/bin/sh
# Runs tests/manual/probe_concurrency.py inside a production backend pod. The image ships no tests/, so the
# harness and its two helpers are copied into the pod's writable /tmp first.
# usage: deploy/probe-concurrency.sh <kube-context> <namespace> [probe args…]
set -eu
CTX="$1"; NS="$2"; shift 2
POD=$(kubectl --context "$CTX" -n "$NS" get pods -l app.kubernetes.io/component=backend -o jsonpath='{.items[0].metadata.name}')
K="kubectl --context $CTX -n $NS"
$K exec "$POD" -- mkdir -p /tmp/probe/tests/e2e /tmp/probe/tests/manual
for f in tests/e2e/__init__.py tests/e2e/speaking_participant.py tests/manual/__init__.py tests/manual/probe_concurrency.py tests/manual/probe_prod_window.py; do
  $K cp "backend/$f" "$POD:/tmp/probe/$f"
done
$K exec "$POD" -- env PYTHONPATH=/tmp/probe:/app python -m "${PROBE_MODULE:-tests.manual.probe_concurrency}" "$@"
