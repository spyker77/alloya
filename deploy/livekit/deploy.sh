#!/bin/bash
set -e
cd "$(dirname "$0")"

# Media-VM deploy. Adapted from the pre-k8s deploy/ pattern: ship non-secret config, never the .env.
# livekit uses UPSTREAM images, so there is no build step — just sync config and (re)start.
# .env.prod lives on the VM and is rotated in place (see .env.prod.example).

REMOTE_HOST="${REMOTE_HOST:-root@78.40.219.7}"
REMOTE_PATH="${REMOTE_PATH:-/apps/livekit}"

echo "Verifying .env.prod exists on ${REMOTE_HOST}..."
if ! ssh "${REMOTE_HOST}" "test -f ${REMOTE_PATH}/.env.prod"; then
  echo "ERROR: ${REMOTE_PATH}/.env.prod is missing on the VM."
  echo "       Copy .env.prod.example there, rename to .env.prod, fill real values, then re-run."
  exit 1
fi

echo "Shipping config (no build — upstream images)..."
ssh "${REMOTE_HOST}" "mkdir -p ${REMOTE_PATH}"
scp compose.yml livekit.yaml sip.yaml nftables.conf provision.sh trunks/inbound-trunk.json "${REMOTE_HOST}:${REMOTE_PATH}/"

echo "Applying firewall (persisted to /etc/nftables.conf so it survives reboot) + (re)starting..."
ssh "${REMOTE_HOST}" "\
  install -m 600 ${REMOTE_PATH}/nftables.conf /etc/nftables.conf && \
  systemctl enable nftables && systemctl restart nftables && \
  cd ${REMOTE_PATH} && docker compose pull && docker compose up -d --remove-orphans && \
  bash provision.sh"

echo "Done. Check: ssh ${REMOTE_HOST} 'cd ${REMOTE_PATH} && docker compose ps'"
