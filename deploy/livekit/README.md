# Telephony media edge (livekit-server + livekit-sip on a VM)

Runs the **media edge** for telephony on a small public-IP VM. `livekit-sip` binds the VM's public IP
for **SIP (5060) + RTP** directly — so there is **no UDP LoadBalancer, no forwarder, no NAT relay**.
The rest of the stack (`livekit-dispatcher`, the bridge, the backend) stays in the k8s cluster and
reaches this VM over the private **BGP VPC**.

The VM sends only signed LiveKit lifecycle webhooks through `/livekit/webhook`. The dispatcher then opens
each call's media WebSocket against the private backend Service injected by Helm; audio does not traverse
the marketing-site ingress.

**Why a VM and not in-cluster?** Timeweb's managed K8s LoadBalancer can't do UDP, and there's no public
UDP path into the cluster. The helm `livekit/` chart (gated `livekit.enabled: false`) is the *in-cluster*
profile for a UDP-LB-capable provider (e.g. Yandex); on Timeweb the media edge lives here. See the
Exolve trunk + cutover steps in [`backend/README.md`](../../backend/README.md) ("Telephony: LiveKit + Exolve").

## Prerequisites

- A **Timeweb cloud server with a public IP**, attached to the **same BGP VPC** as the cluster, **2 vCPU / 4 GB**
  to start (audio is light — resize/measure during the go/no-go; see sizing note below).
- Docker + Compose, and `nftables`, installed on the VM. **Enable Docker on boot** (`systemctl enable docker`) so `restart: unless-stopped` brings the stack back after a reboot; `deploy.sh` installs the firewall to `/etc/nftables.conf` and enables the `nftables` service, so it persists across reboot too.
- The Exolve **SIP trunk** provisioned with **this VM's public IP** registered (IP-auth) — see `backend/README.md`.

## Fill these placeholders before deploying

| File | Placeholder | Value | Status |
|---|---|---|---|
| `deploy.sh` | `<MEDIA_VM_PUBLIC_IP>` | `78.40.219.7` (or override via `REMOTE_HOST`) | ✓ filled |
| `livekit.yaml` | `<VM_VPC_IP>` | `192.168.0.14` (VM's private VPC IP) | ✓ filled |
| `livekit.yaml` | `<DISPATCHER_HOST>` | `alloya.ru` (path-routed `/livekit/webhook`, reuses cert — no new DNS) | ✓ filled |
| `nftables.conf` | `EXOLVE_CIDRS` | `80.75.130.99` (outbound) + `80.75.130.101` (inbound) | ✓ filled |
| `.env.prod` (on VM) | `<LIVEKIT_API_SECRET>` | the LiveKit signing secret (same as the cluster's `alloya-livekit` secret) | ✓ in place — never in git, so refill it on every VM rebuild |

## Deploy

```bash
# one-time, on the VM: place secrets (never shipped over the wire)
scp .env.prod.example root@<MEDIA_VM_PUBLIC_IP>:/apps/livekit/.env.prod   # then edit in place, fill values

# from this directory, every deploy:
./deploy.sh
```

`deploy.sh` ships `compose.yml` + the configs + `nftables.conf`, applies the firewall, and `docker compose
pull && up -d`. It uses `~/.ssh/id_ed25519_alloya` when present; otherwise configure SSH normally or pass
`SSH_IDENTITY_FILE=/path/to/key`. No build step — livekit uses upstream images (pinned).

Keep server, SIP and Valkey versions aligned with `compose.test.yml` and `helm/values.yaml`.
Before an authorized upgrade, run the media E2E matrix, verify there are no active rooms and preserve
the deployed configuration, resolved images and Valkey data for rollback. This single-node restart
interrupts any live calls; do not treat an application rollout as a media-VM upgrade.
Both media services wait for Valkey to answer PING successfully, including after loading persisted data.

## Rebuild a VM from scratch (bootstrap.sh)

`deploy.sh` updates an *existing* VM and re-applies/verifies the committed key-only SSH policy on every run;
**`bootstrap.sh` prepares a bare one** — the OS packages, `fail2ban`, `unattended-upgrades`, and the VPC
interface. It writes **no media configs** — those stay in this directory and ship via `deploy.sh` (single
source, zero drift).

Rebuild flow: create an Ubuntu 24.04 VM, select your SSH key (Timeweb injects it into root). Run
`bootstrap.sh` once — either **paste it as the VM's cloud-init user-data** (a `#!` script is valid
user-data) or `scp` it over and run it. Then ship the configs the normal way:

    scp .env.prod root@<vm>:/apps/livekit/.env.prod   # the secret — never in bootstrap.sh
    ./deploy.sh                                        # from the repo: configs + firewall + compose + provision

VM-specific to check on a rebuild: the VPC interface name (`eth1`) + VPC IP (`192.168.0.14`). If the new
VM's VPC IP differs, update `livekit.yaml` `node_ip`, the netplan block in `bootstrap.sh`, and the
cluster's `livekit.apiUrl` (`ws://<vpc-ip>:7880`).

## Provision the SIP trunks (automatic, idempotent)

`deploy.sh` runs `provision.sh` after the stack is up — **create-if-not-exists by name**, so a fresh VM or
rebuild restores everything from code with no manual steps. The backend resolves the **outbound trunk by
name** (`exolve-outbound`), so its id may change freely on re-provision — nothing to pin in `values-prod`.

`provision.sh` reconciles two static objects: a **catch-all inbound trunk** (`numbers: []`, Exolve
`.101` only — the VM accepts any DID and the backend resolves the workspace by the called number) and the
**outbound trunk** (`exolve-outbound` → `80.75.130.99`). Run it standalone with `ssh root@78.40.219.7 'cd /apps/livekit && bash provision.sh'`.
The **individual dispatch rule** (`exolve-inbound-dispatch`, one room per call under `alloya-call_…`) is owned by
the dispatcher, which reconciles it against the current trunk id and prefix at every start and hourly
(`reconcile_platform_dispatch_rule_task`); trunk content changes still require deliberate replacement, and a
replacement mints a new trunk id — so after replacing a trunk, roll the dispatcher from the cluster side
(`kubectl -n alloya-prod rollout restart deploy/alloya-livekit-dispatcher`) instead of waiting up to an hour
for the sweep, or inbound calls ring unanswered until then.

## Verify

```bash
ssh root@<MEDIA_VM_PUBLIC_IP> 'cd /apps/livekit && docker compose ps && docker compose logs --tail=50 livekit-sip'
```

Then the real-call go/no-go (latency < ~300 ms, DTMF, barge-in) per `backend/README.md`.

## Notes

- **Sizing:** ~0.05–0.1 vCPU per concurrent audio call; 2 vCPU/4 GB handles ~25–50 concurrent. Keep the
  `sip.yaml` `rtp_port` range matched to capacity (`10000-10200` ≈ ~100 calls).
- **HA / scale:** a single VM is a SPOF. For an SLA: a second VM + livekit distributed mode (add `redis:`
  to both configs pointing at a shared redis) + Exolve pointed at both public IPs. Not needed at launch.
- **Security:** the VM is the only public surface — keep `nftables` Exolve-only and API/RTC on the VPC.
  Port 22 remains public, so `deploy.sh` installs the committed `sshd-hardening.conf`, validates `sshd -t`,
  reloads the daemon, and verifies password, keyboard-interactive and password-root login are disabled before
  it applies the firewall.
