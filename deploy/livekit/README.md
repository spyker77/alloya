# Telephony media edge (livekit-server + livekit-sip on a VM)

Runs the **media edge** for telephony on a small public-IP VM. `livekit-sip` binds the VM's public IP
for **SIP (5060) + RTP** directly — so there is **no UDP LoadBalancer, no forwarder, no NAT relay**.
The rest of the stack (`livekit-dispatcher`, the bridge, the backend) stays in the k8s cluster and
reaches this VM over the private **BGP VPC**.

The VM sends only signed LiveKit lifecycle webhooks through `/livekit/webhook`. The dispatcher then opens
each call's media WebSocket against the private backend Service injected by Helm; audio does not traverse
the marketing-site ingress.

**Why a VM and not in-cluster?** Timeweb's managed K8s LoadBalancer can't do UDP, and there's no public
UDP path into the cluster. The helm `livekit/` server and SIP deployments (gated by `livekit.server.inCluster`) is the *in-cluster*
profile for a UDP-LB-capable provider (e.g. Yandex); on Timeweb the media edge lives here. See the
Exolve trunk + cutover steps in [`backend/README.md`](../../backend/README.md) ("Telephony: LiveKit + Exolve").

## Prerequisites

- A **Timeweb cloud server with a public IP**, attached to the **same BGP VPC** as the cluster, **2 vCPU / 4 GB**
  to start (audio is light — resize/measure during the go/no-go; see sizing note below).
- Docker + Compose, and `nftables`, installed on the VM. **Enable Docker on boot** (`systemctl enable docker`) so `restart: unless-stopped` brings the stack back after a reboot; `deploy.sh` installs the firewall to `/etc/nftables.conf` and makes Docker depend on a successful nftables start at boot. This dependency applies to the dedicated media VM.
- The Exolve **SIP trunk** provisioned with **this VM's public IP** registered (IP-auth) — see `backend/README.md`.

## Fill these placeholders before deploying

| File | Placeholder | Value | Status |
| --- | --- | --- | --- |
| `deploy.sh` | `<MEDIA_VM_PUBLIC_IP>` | `78.40.219.7` (or override via `REMOTE_HOST`) | ✓ filled |
| `livekit.yaml` | `<VM_VPC_IP>` | `192.168.0.14` (VM's private VPC IP) | ✓ filled |
| `livekit.yaml` | `<DISPATCHER_HOST>` | `alloya.ru` (path-routed `/livekit/webhook`, reuses cert — no new DNS) | ✓ filled |
| `nftables.conf` | Carrier SIP and RTP sources | Exolve only | ✓ filled |
| `.env.prod` (on VM) | `<LIVEKIT_API_SECRET>` | the LiveKit signing secret (same as the cluster's `alloya-livekit` secret) | ✓ in place — never in git, so refill it on every VM rebuild |

## Deploy

```bash
# one-time, on the VM: place secrets (never shipped over the wire)
scp .env.prod.example root@<MEDIA_VM_PUBLIC_IP>:/apps/livekit/.env.prod   # then edit in place, fill values

# from this directory, every deploy:
./deploy.sh
```

`deploy.sh` ships `compose.yml` + the configs + `nftables.conf`, atomically reloads the media firewall table, then pulls the pinned images and recreates the two media services to load their configuration. Run it in a drained window. It uses `~/.ssh/id_ed25519_alloya` when present; otherwise configure SSH normally or pass
`SSH_IDENTITY_FILE=/path/to/key`. No build step — livekit uses upstream images (pinned).

Keep server, SIP and Valkey versions aligned with `compose.test.yml` and `helm/values.yaml`.
Before an authorized upgrade, run the media E2E matrix, verify there are no active rooms and preserve
the deployed configuration, resolved images and Valkey data for rollback. This single-node restart
interrupts any live calls; do not treat an application rollout as a media-VM upgrade.
On Timeweb the release tag deploys the application and dispatcher through Helm. The public-IP VM has its own rollout. Follow [Private RTC port cutover](#private-rtc-port-cutover) for the switch to UDP 50000.

For in-cluster media (`livekit.server.inCluster: true`), pause admissions and drain rooms before
upgrading or rolling back the Helm release. The server and SIP deployments both restart when their
shared configuration changes. Verify two-way audio and UDP 50000 at the server pod before resuming.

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
VM's VPC IP differs, update the RTC address and interface filter in `livekit.yaml`, the RTC exceptions in `nftables.conf`, the netplan block in `bootstrap.sh` and the cluster's `livekit.apiUrl`. Confirm the VM and SIP container use the DNS stub listed below and reserve host UID/GID 31061 for SIP.

## Provision the SIP trunks (automatic, idempotent)

`deploy.sh` runs `provision.sh` after Compose starts. It checks both platform trunk names before creating
either missing trunk. A single match is preserved. An unreadable inventory or duplicate name stops provisioning.
The backend resolves `exolve-outbound` by name.

`provision.sh` reconciles two static objects: a **catch-all inbound trunk** (`numbers: []`, Exolve
`.101` only — the VM accepts any DID and the backend resolves the workspace by the called number) and the
**outbound trunk** (`exolve-outbound` → `80.75.130.99`). Run it standalone with `ssh root@78.40.219.7 'cd /apps/livekit && bash provision.sh'`.
The **individual dispatch rule** (`exolve-inbound-dispatch`, one room per call under `alloya-call_…`) is owned by
the dispatcher, which reconciles the rule's trunk ID, platform trunk attribute and room prefix at startup and hourly
(`reconcile_platform_dispatch_rule_task`); trunk content changes still require deliberate replacement, and a
replacement mints a new trunk id — so after replacing a trunk, roll the dispatcher from the cluster side
(`kubectl -n alloya-prod rollout restart deploy/alloya-livekit-dispatcher`) instead of waiting up to an hour
for the sweep, or inbound calls ring unanswered until then.

## Connecting customer carriers

The Exolve-facing firewall and platform trunk accept calls to rented numbers and forwarding receivers. An existing business number can forward to its assigned receiver. Keep the Exolve signaling and media rules when deploying the VM.

New customer SIP connections are outbound only. A `sips:` carrier address or proxy requires TLS signaling to the configured carrier host. The optional proxy replaces the destination host. This does not establish TLS on onward hops or encrypt RTP. If a restored number requests TLS but stores a plaintext transport, outgoing calls and reconnect are blocked. Preserve its inbound binding and reconcile the saved transport and the outbound LiveKit trunk to TLS. The verified workspace supplies its carrier server, transport, business number and credentials. The service creates one outbound trunk for that number. The carrier must authorize the presented caller ID and is responsible for the approved label. No inbound credentials, public SIP listener change or carrier-specific allowlist is required for enrollment. The carrier must support two-way media on the network path; qualify it separately with company-owned lines.

For outbound IP authentication the dashboard shows the external VM's signaling address from Helm (`livekit.sipStaticIp` and `livekit.sip.sipPort`). UDP originates from the configured SIP port. TCP and TLS use ephemeral source ports, so the form shows only the IP for those transports. Verify egress and update the Helm values when replacing the VM. The in-cluster profile does not publish the load balancer's inbound address as outbound identity.

The stock SIP process runs as host UID/GID 31061. Its outgoing traffic can reach public unicast IPv4 destinations. The private exceptions are DNS at `127.0.0.53:53` (UDP/TCP), Valkey and the LiveKit API at `127.0.0.1` (TCP 6379 and 7880), and room media at `192.168.0.14` (UDP 50000 and TCP 7881). These sockets are reachable by destination regardless of the payload. Other VM processes keep their own network access. Customer carriers must return RTP from the negotiated address and port for the existing ingress policy to admit it.

Existing dedicated inbound trunks retain their DID and dispatch binding. If a bound trunk is missing, reconcile it explicitly. Any source IP restriction on a dedicated inbound trunk blocks automatic reconnect and password rotation for that number. On managed routes, rotation preserves independent carrier settings. After a transient provider failure, retry a partial rotation with the same password. If an operator adds a source restriction mid-rotation, the outbound password may already have changed. Reconcile both trunks before retrying.

Use one normal Helm release. For this first upgrade, schedule a quiet window with no number registrations, reconnects, password changes or account deletions in flight. Resume them after Helm reports the backend, dispatcher, workers and frontend ready. Components update concurrently; the workflow waits for readiness but does not pause customer traffic. Drain outbound dials before this upgrade as well. Refused dials can write new end-reason values to calls and sessions; after the first such write, rollback readers must understand those values. Older backends assume a DID accepts inbound and may recreate inbound trunks on reconnect. After accepting outbound-only registrations, retain the new admission and reconnect behavior on rollback. Once a SIP deletion has been queued, keep a compatible cleanup worker until its writers have stopped and pending SIP revocations are resolved. During the first upgrade to signed trunk identity, a new inbound call handled by an old dispatcher can be refused until the rollout finishes.

Verify a real forwarded call reaches the intended assistant with two-way audio before listing a carrier as supported.

## Private RTC port cutover

1. Before the production tag, coordinate a quiet window. Hold new incoming calls, individual dials, scheduled callbacks and campaign starts, including the producers of queued jobs. Let admitted dials finish. Hold number registrations, reconnects, rotations and account deletion while the old and new application versions could coexist. The release workflow does not enforce these holds.
2. On the media VM, check the call dashboard and list rooms using the pinned CLI below. Continue once pending admissions are drained and the room list is empty. Confirm `tcpdump` is installed and identify the private interface that owns `192.168.0.14`. Preserve the previous non-secret config, running image IDs and a recoverable Valkey backup in RU. Keep the existing `.env.prod` on the VM.

   ```sh
   cd /apps/livekit
   docker run --rm --network host --env-file .env.prod \
     -e LIVEKIT_URL=ws://127.0.0.1:7880 livekit/livekit-cli:v2.16.7 room list
   ip -br -4 addr
   command -v tcpdump
   ```

3. From the release checkout run `./deploy/livekit/deploy.sh` while drained. It syncs the edge configuration, applies the firewall, starts Compose and checks platform trunks. It waits for the SIP listener under UID 31061 and the server API. Verify the running policy, UDP listener and local HTTP endpoint on the VM. Preserve the private-only firewall rule and the separate carrier RTP pool.

   ```sh
   cd /apps/livekit
   nft list chain inet filter sip_output
   docker compose ps
   ss -lunp 'sport = :50000'
   curl -fsS --retry 10 --retry-connrefused --retry-delay 1 http://127.0.0.1:7880/
   ```

4. Complete the normal Helm release with admissions held. Check that the migration and rollout succeeded. From the cluster administration shell, check the running dispatcher's log for a successful platform binding. Its HTTP health check can succeed while reconciliation retries.

   ```sh
   kubectl -n alloya-prod rollout status deploy/alloya-livekit-dispatcher
   kubectl -n alloya-prod logs deploy/alloya-livekit-dispatcher --since=15m | grep -F "reconciled to trunk 'exolve-inbound'"
   ```

   On the VM the following lists the rules without changing them. Expect exactly one `exolve-inbound-dispatch`, bound to the `exolve-inbound` trunk ID, with the same ID in `alloya.platformTrunk` and the individual room prefix `alloya-call`. Stop and resolve any ambiguous binding before admitting calls.

   ```sh
   cd /apps/livekit
   docker run --rm --network host --env-file .env.prod \
     -e LIVEKIT_URL=ws://127.0.0.1:7880 livekit/livekit-cli:v2.16.7 sip dispatch list --json | \
     jq '.items[]? | select(.name == "exolve-inbound-dispatch") | {trunkIds, attributes, rule}'
   ```

5. With other calls held, permit one controlled telephone call to an assigned аллоя number. Start the following on the VM **before dialing**. Set `rtc_if` to the private interface found above (normally `eth1`). This prints packet headers only. The filter selects RTP-version-2 data at the VM endpoint and excludes STUN, DTLS and RTCP. It does not write a capture file.

   ```sh
   rtc_if=eth1
   sudo timeout 90 tcpdump -p -nn -q -tttt -l -i "$rtc_if" \
     'ip and udp and ((dst host 192.168.0.14 and dst port 50000) or (src host 192.168.0.14 and src port 50000)) and (udp[8] & 0xc0 = 0x80) and (udp[9] < 192 or udp[9] > 223)'
   ```

   Hear the expected assistant's greeting. Ask an unannounced question, then a follow-up that changes one detail. Hear a complete answer reflecting the change and check the two caller turns in that call's journal. In the same time window require sustained packet lines both **cluster peer → 192.168.0.14.50000** and **192.168.0.14.50000 → cluster peer**. The bridge can use different peer ports for sending and receiving. One call at a time and the private interface exclude traffic between the two co-located VM services. A listening socket, signaling packets, browser demo or successful TCP fallback alone cannot pass this check.

6. Reopen traffic after both the heard result and UDP check pass. If either fails, keep admissions held. Check the bound address, the VPC route and the existing VPC firewall rule, then repeat one controlled call. For a rollback to the old RTC port range, keep admissions held, keep the private RTC interface pin and change the SIP UID’s UDP exception on `192.168.0.14` to the same range as the server. Apply both configurations through the media rollout and verify two-way audio before reopening. Restoring the old unrestricted firewall would also reopen private destinations. Application rollback has separate database and SIP compatibility limits described above.

## Notes

- **Sizing:** ~0.05–0.1 vCPU per concurrent audio call; 2 vCPU/4 GB handles ~25–50 concurrent. Keep the
  `sip.yaml` `rtp_port` range matched to capacity (`10000-10200` ≈ ~100 calls).
- **HA / scale:** a single VM is a SPOF. For an SLA: a second VM + livekit distributed mode (add `redis:`
  to both configs pointing at a shared redis) + Exolve pointed at both public IPs. Not needed at launch.
- **Security:** the VM is the only public surface — keep API/RTC on the VPC. Public SIP and RTP ingress remains restricted to Exolve; the API and RTC remain private.
  Port 22 remains public, so `deploy.sh` installs the committed `sshd-hardening.conf`, validates `sshd -t`,
  reloads the daemon, and verifies password, keyboard-interactive and password-root login are disabled before
  it applies the firewall.
