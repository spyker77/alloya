#!/bin/bash
# Idempotent SIP provisioning — reconciles the catch-all inbound trunk, the outbound trunk, and the dispatch
# rule from code (create-if-not-exists, matched by name via jq on --json output). Safe to re-run; deploy.sh
# runs it after the stack is up. The backend resolves the outbound trunk by NAME, so its id may change freely.
# A *config change* to an existing object (e.g. editing inbound-trunk.json) needs the old one deleted first —
# `lk sip` has no update; create-if-not-exists won't replace it. Requires `jq` on the host (bootstrap.sh).
set -e
cd "$(dirname "$0")"

LK="docker run --rm -i --network host --env-file ./.env.prod -e LIVEKIT_URL=ws://127.0.0.1:7880 livekit/livekit-cli:v2.16.7"

echo "Waiting for livekit-server to accept SIP API calls..."
for _ in $(seq 1 30); do $LK sip inbound list </dev/null >/dev/null 2>&1 && break; sleep 2; done

if ! $LK sip inbound list --json </dev/null 2>/dev/null | jq -e '.items[] | select(.name == "exolve-inbound")' >/dev/null; then
  echo "Creating inbound trunk (catch-all)..."
  $LK sip inbound create - <./inbound-trunk.json
fi

if ! $LK sip outbound list --json </dev/null 2>/dev/null | jq -e '.items[] | select(.name == "exolve-outbound")' >/dev/null; then
  echo "Creating outbound trunk..."
  $LK sip outbound create --name exolve-outbound --address 80.75.130.99 --numbers "*" </dev/null
fi

# Reconcile the dispatch rule against the CURRENT trunk id — not just its name. `lk sip` recreates the trunk
# with a fresh id on any config change, and the rule binds by id; matching the rule by name alone leaves it
# pinned to the deleted trunk, so inbound calls match the trunk but no rule applies → ring, never answered.
# .sipTrunkId / .trunkIds are protojson camelCase (verified against the CLI's --json).
IN=$($LK sip inbound list --json </dev/null 2>/dev/null | jq -r '.items[] | select(.name == "exolve-inbound") | .sipTrunkId')
BOUND=$($LK sip dispatch list --json </dev/null 2>/dev/null | jq -r '.items[] | select(.name == "exolve-inbound-dispatch") | .trunkIds[0] // empty')
PREFIX=$($LK sip dispatch list --json </dev/null 2>/dev/null | jq -r '.items[] | select(.name == "exolve-inbound-dispatch") | .rule.dispatchRuleIndividual.roomPrefix // empty')
if [ "$BOUND" != "$IN" ] || [ "$PREFIX" != "alloya-call" ]; then
  echo "Reconciling dispatch rule (bound='$BOUND' current trunk='$IN' prefix='$PREFIX')..."
  OLD=$($LK sip dispatch list --json </dev/null 2>/dev/null | jq -r '.items[] | select(.name == "exolve-inbound-dispatch") | .sipDispatchRuleId // empty')
  [ -n "$OLD" ] && $LK sip dispatch delete "$OLD" </dev/null
  $LK sip dispatch create --name exolve-inbound-dispatch --trunks "$IN" --individual alloya-call </dev/null
fi

echo "Provisioning reconciled."
