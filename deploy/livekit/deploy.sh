#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

# Media-VM deploy. Adapted from the pre-k8s deploy/ pattern: ship non-secret config, never the .env.
# livekit uses UPSTREAM images, so there is no build step — just sync config and (re)start.
# .env.prod lives on the VM and is rotated in place (see .env.prod.example).

REMOTE_HOST="${REMOTE_HOST:-root@78.40.219.7}"
REMOTE_PATH="${REMOTE_PATH:-/apps/livekit}"
SSH_IDENTITY_FILE="${SSH_IDENTITY_FILE:-}"
if [[ -z "${SSH_IDENTITY_FILE}" && -f "${HOME}/.ssh/id_ed25519_alloya" ]]; then
  SSH_IDENTITY_FILE="${HOME}/.ssh/id_ed25519_alloya"
fi

SSH_ARGS=(-o BatchMode=yes)
SCP_ARGS=(-o BatchMode=yes)
if [[ -n "${SSH_IDENTITY_FILE}" ]]; then
  if [[ ! -f "${SSH_IDENTITY_FILE}" ]]; then
    echo "ERROR: SSH identity not found: ${SSH_IDENTITY_FILE}"
    exit 1
  fi
  SSH_ARGS+=(-i "${SSH_IDENTITY_FILE}" -o IdentitiesOnly=yes)
  SCP_ARGS+=(-i "${SSH_IDENTITY_FILE}" -o IdentitiesOnly=yes)
fi

echo "Verifying .env.prod exists on ${REMOTE_HOST}..."
if ! ssh "${SSH_ARGS[@]}" "${REMOTE_HOST}" "test -f ${REMOTE_PATH}/.env.prod"; then
  echo "ERROR: ${REMOTE_PATH}/.env.prod is missing on the VM."
  echo "       Copy .env.prod.example there, rename to .env.prod, fill real values, then re-run."
  exit 1
fi

echo "Shipping config (no build — upstream images)..."
ssh "${SSH_ARGS[@]}" "${REMOTE_HOST}" "mkdir -p ${REMOTE_PATH}"
scp "${SCP_ARGS[@]}" compose.yml livekit.yaml sip.yaml nftables.conf docker-nftables.conf sshd-hardening.conf provision.sh trunks/inbound-trunk.json "${REMOTE_HOST}:${REMOTE_PATH}/"

echo "Enforcing key-only SSH, applying the persistent firewall, and (re)starting..."
ssh "${SSH_ARGS[@]}" "${REMOTE_HOST}" "\
  install -m 644 ${REMOTE_PATH}/sshd-hardening.conf /etc/ssh/sshd_config.d/00-alloya-hardening.conf && \
  sshd -t && (systemctl reload ssh || systemctl reload sshd) && \
  sshd -T | grep -qx 'passwordauthentication no' && \
  sshd -T | grep -qx 'kbdinteractiveauthentication no' && \
  sshd -T | grep -Eq '^permitrootlogin (prohibit-password|without-password)' && \
  nft -c -f ${REMOTE_PATH}/nftables.conf && \
  install -m 600 ${REMOTE_PATH}/nftables.conf /etc/nftables.conf && \
  systemctl enable nftables && systemctl reload-or-restart nftables && \
  install -Dm644 ${REMOTE_PATH}/docker-nftables.conf /etc/systemd/system/docker.service.d/20-alloya-firewall.conf && \
  systemctl daemon-reload && \
  cd ${REMOTE_PATH} && docker compose pull && \
  docker compose up -d --remove-orphans --force-recreate livekit-server livekit-sip && \
  bash provision.sh"

echo "Media rollout complete."
