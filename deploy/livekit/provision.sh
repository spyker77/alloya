#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

LK="docker run --rm -i --network host --env-file ./.env.prod -e LIVEKIT_URL=ws://127.0.0.1:7880 livekit/livekit-cli:v2.16.7"

list_trunks() {
  $LK sip "$1" list --json </dev/null | jq -ces '
    if length != 1 then error("Invalid LiveKit inventory") else .[0] end |
    if . == {} then [] else .items end |
    if type == "array" and all(.[]; (.sipTrunkId | type == "string" and length > 0))
    then . else error("Invalid trunk list") end'
}

echo "Waiting for the SIP listener and server API..."
for attempt in $(seq 1 30); do
  if ss -Hluen 'sport = :5060' | grep -Eq ' uid:31061( |$)' && $LK sip inbound list </dev/null >/dev/null 2>&1; then
    break
  fi
  if [[ $attempt == 30 ]]; then
    echo "SIP listener or server API unavailable" >&2
    exit 1
  fi
  sleep 2
done

platform_trunk_count() {
  list_trunks "$1" | jq -er --arg name "$2" '
    map(select(.name == $name)) | length |
    if . > 1 then error("Duplicate platform trunk: " + $name) else . end'
}

inbound_count=$(platform_trunk_count inbound exolve-inbound)
outbound_count=$(platform_trunk_count outbound exolve-outbound)
if [[ $inbound_count == 0 ]]; then
  echo "Creating inbound trunk (catch-all)..."
  $LK sip inbound create - <./inbound-trunk.json
fi

if [[ $outbound_count == 0 ]]; then
  echo "Creating outbound trunk..."
  $LK sip outbound create --name exolve-outbound --address 80.75.130.99 --numbers "*" </dev/null
fi

echo "Provisioning reconciled."
