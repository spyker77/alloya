#!/bin/bash
# One-time bare-VM bootstrap for the media edge: OS packages + the hardening that deploy.sh does NOT
# manage (key-only SSH, fail2ban, auto security updates, the VPC interface). Run it two ways:
#   * paste it as the VM's cloud-init user-data (a #! script is valid user-data), OR
#   * scp it over and run it once.
# It writes NO media configs — those stay in deploy/livekit/ and ship via ./deploy.sh (single source).
set -e

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq docker.io docker-compose-v2 nftables fail2ban unattended-upgrades jq
systemctl enable --now docker

# Key-only SSH. 00- sorts before cloud-init's 50-cloud-init.conf, so this first-match wins.
cat > /etc/ssh/sshd_config.d/00-alloya-hardening.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
EOF
systemctl reload ssh || systemctl restart ssh

cat > /etc/fail2ban/jail.d/sshd.local <<'EOF'
[sshd]
enabled = true
backend = systemd
maxretry = 5
bantime = 1h
findtime = 10m
EOF
systemctl enable --now fail2ban

cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
systemctl enable --now unattended-upgrades

# RTP/media UDP tuning — Linux defaults (rmem_max ~208KB, netdev_max_backlog 1000) drop packets under
# concurrent-call burst → audio jitter. Bumped for the media edge; cap only (sockets opt in, no extra idle RAM).
cat > /etc/sysctl.d/90-livekit-media.conf <<'EOF'
net.core.rmem_max = 16777216
net.core.wmem_max = 16777216
net.core.netdev_max_backlog = 16384
EOF
sysctl --system >/dev/null

# The VM has IPv6 addresses assigned but no IPv6 route (Timeweb), so pion/livekit-sip spammed udp6
# "network is unreachable" gathering IPv6 STUN + ICE candidates on every call. Disable IPv6 → IPv4-only media.
cat > /etc/sysctl.d/91-disable-ipv6.conf <<'EOF'
net.ipv6.conf.all.disable_ipv6 = 1
net.ipv6.conf.default.disable_ipv6 = 1
EOF
sysctl --system >/dev/null

# VPC interface for the in-cluster bridge/dispatcher to reach livekit-server. VM-SPECIFIC: verify the
# interface name (eth1) + IP on a rebuild; if the VPC IP differs, also update livekit.yaml node_ip and
# the cluster's livekit.apiUrl (ws://<vpc-ip>:7880).
cat > /etc/netplan/60-vpc.yaml <<'EOF'
network:
  version: 2
  ethernets:
    eth1:
      addresses: [192.168.0.14/24]
EOF
chmod 600 /etc/netplan/60-vpc.yaml
netplan apply || true

echo "Bootstrap done. Place /apps/livekit/.env.prod, then run ./deploy.sh from the repo to ship configs + start."
