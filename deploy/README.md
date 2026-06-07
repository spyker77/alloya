# Brand-protection placeholders

Static `Скоро` pages for domains we own but haven't launched. Currently:

- `alloya.kz` — served from a 1 GB Almaty VPS to satisfy KazNIC's local-hosting requirement for `.kz` domains.

Two files: [`Caddyfile`](./Caddyfile) (auto-HTTPS via Let's Encrypt, security headers) and [`index.html`](./index.html) (single static page, inline CSS, inline aloe SVG, no external requests).

## Prerequisites

- Clean Ubuntu 22.04 VPS, ports 80 + 443 reachable from the public internet.
- DNS records pointed at the VPS IP (apex + `www`):

  ```bash
  alloya.kz       A   <VPS IP>
  www.alloya.kz   A   <VPS IP>
  ```

  Add `AAAA` records too if the box has IPv6.

## Initial setup on a clean server

```bash
# 1. Install Caddy from the official APT repo
sudo apt update
sudo apt install -y debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' \
  | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
  | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt update
sudo apt install -y caddy

# 2. Open the firewall
sudo ufw allow 80,443/tcp

# 3. Upload the files (from your laptop, in this directory)
scp Caddyfile     root@<VPS IP>:/etc/caddy/Caddyfile
scp index.html    root@<VPS IP>:/tmp/index.html

# 4. On the server, place index.html in the document root
ssh root@<VPS IP>
sudo mkdir -p /var/www/alloya-kz
sudo mv /tmp/index.html /var/www/alloya-kz/index.html

# 5. Reload Caddy — it auto-provisions the Let's Encrypt cert on first request
sudo systemctl reload caddy
```

## Verify

```bash
sudo systemctl status caddy --no-pager
curl -I https://alloya.kz             # → HTTP/2 200, Strict-Transport-Security present
curl -I https://www.alloya.kz         # → HTTP/2 301 → https://alloya.kz
```

Browser check: visit `https://alloya.kz`. Padlock present (cert valid), the brand mark + "Скоро в Казахстане." renders centered on a dark background.

## Updating the page

Edit `index.html` locally, then:

```bash
scp index.html root@<VPS IP>:/var/www/alloya-kz/index.html
```

No Caddy reload needed — `file_server` serves the new file on next request.

If you change `Caddyfile`:

```bash
scp Caddyfile root@<VPS IP>:/etc/caddy/Caddyfile
ssh root@<VPS IP> 'sudo systemctl reload caddy'
```

## Adding a second domain later (e.g. `alloya.by`)

1. Provision a VPS in the target jurisdiction (or reuse an existing one if local-hosting rules permit).
2. Copy this directory's pattern: duplicate `Caddyfile` and `index.html`, swap `alloya.kz` → `alloya.by` and the locale strings.
3. Run the same initial-setup steps above against the new VPS.

## Notes

- The Caddy ACME registration email in `Caddyfile` is the contact Let's Encrypt uses for renewal failure notices. Keep it monitored.
- Access logs land at `/var/log/caddy/alloya-kz.log` with 10 MiB rotation × 5 files. Rarely useful — placeholders get minimal traffic.
- The VPS only needs to run Caddy. ~30 MB RAM on the 1 GB box; the other ~970 MB sits idle.
