# Nginx Reverse Proxy for HTTPS (Network Mode)

**Note:** VAF includes an **integrated HTTPS proxy**. If you enable **Local Network** and **SSL/TLS** in settings and set certificate/key paths, VAF starts the proxy on port 443 (or `local_network_https_port`, e.g. 8443 on Windows). **Nginx is not required** - the integrated proxy is the single HTTPS entry point (localhost and LAN). It forwards every path (the pages, `/api` and `/ws`) to the internal backend channel, which serves the web interface itself, and allows all HTTP methods (so login and API calls work). See [NETWORK_FEATURES.md](NETWORK_FEATURES.md).

**Private networks only.** nginx here terminates TLS for devices on your LAN or VPN. Do not use it to publish VAF on the internet; see "Scope: private networks only" in [NETWORK_FEATURES.md](NETWORK_FEATURES.md#scope-private-networks-only). The `allow` and `deny` lines below are required, not optional: VAF judges the address of every request itself, pages included, but only by the `X-Forwarded-For` nginx writes, and those lines refuse every other address at nginx's HTTP step. They act after the TLS handshake: only a firewall keeps the handshake, and with it the certificate, from other devices.

If you would rather use **Nginx** instead (e.g. for advanced configuration), the following applies.

If you want to run VAF in network mode with **HTTPS** (e.g. accessing it from other devices at `https://192.168.2.114`), you can use **Nginx** as a reverse proxy. Nginx handles TLS; VAF keeps running over HTTP (localhost).

**Result (with Nginx):**
- **On the same PC:** `http://localhost:8001` as usual (without Nginx; `http://localhost:8005` while TLS is on in VAF).
- **Other devices on the network:** `https://<YOUR-IP>` (e.g. `https://192.168.2.114`) – Nginx terminates SSL and forwards to VAF.

---

## Prerequisites

- Nginx installed (Windows: [nginx for Windows](https://nginx.org/en/docs/windows.html), Linux/macOS: `apt install nginx` / `brew install nginx`).
- An SSL certificate and key: VAF's own (`~/.vaf/ssl/server.pem` and `server-key.pem`), or one of your own (`vaf server cert show` prints which one VAF serves).

---

## VAF Settings

- **Local Network:** enabled. VAF then binds only to 127.0.0.1 – access **only** via Nginx (https://your-IP).
- **SSL/TLS in VAF:** always on in network mode (the setting is forced in `vaf/core/config.py`). The backend's main port 8001 then speaks HTTPS, and VAF runs a plain HTTP channel on `127.0.0.1:8005` next to it: that channel is what Nginx forwards `/api` and `/ws` to. The integrated HTTPS proxy keeps running too; with Nginx on 443 it falls back to 8443.

---

## Nginx Configuration

Create a file (e.g. `vaf-https.conf`) and include it in your Nginx installation.

**Adjust the paths:**
- `ssl_certificate` / `ssl_certificate_key`: path to your certificate and key (e.g. the ones used by VAF).
- Optional: `listen 8443` instead of `443` if 443 is already in use.

```nginx
# VAF behind Nginx with HTTPS
# Include it e.g. in nginx.conf: include /path/to/vaf-https.conf;

map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}

server {
    listen 443 ssl;
    server_name _;   # or your IP / hostname

    ssl_certificate     /pfad/zu/deinem/cert.pem;
    ssl_certificate_key /pfad/zu/deinem/key.pem;

    # Required: only the LAN (and your VPN) may connect. VAF checks the address of
    # every request itself (pages, /api and /ws, from X-Forwarded-For); these lines answer
    # every other address at the HTTP step. They come after the TLS handshake, so only a
    # firewall keeps the certificate from other devices. Keep the ranges you use. A
    # forward in front of nginx must keep the client's address (or everything arrives as
    # 127.0.0.1); never expose this server publicly, it is for the LAN and the VPN only.
    allow 127.0.0.1;
    allow 192.168.0.0/16;
    allow 10.0.0.0/8;
    allow 172.16.0.0/12;
    # allow 100.64.0.0/10;   # a mesh VPN such as Tailscale, when you admit it in VAF
    deny all;

    # Everything: the pages of the web interface, which the backend serves itself,
    # the API and the notification sounds
    location / {
        proxy_pass http://127.0.0.1:8005;
        proxy_http_version 1.1;
        proxy_set_header Host $proxy_host;
        proxy_set_header X-Forwarded-Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    # WebSocket (Backend)
    location /ws {
        proxy_pass http://127.0.0.1:8005;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_set_header Host $proxy_host;
        proxy_set_header X-Forwarded-Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

**Why these forwarding headers.** VAF's origin guard (see [NETWORK_FEATURES.md](NETWORK_FEATURES.md#origin-guard-every-mode)) refuses a browser request whose `Host` is a DNS name, because that is what a DNS-rebinding page looks like. Keep `Host` at the upstream address (`$proxy_host`) and pass the name the browser used as `X-Forwarded-Host`, with `X-Forwarded-Proto` `https`: the browser's `Origin` then matches `https://` + `X-Forwarded-Host` and is recognised as VAF's own. `X-Forwarded-For` is set to `$remote_addr`, which names exactly the client nginx saw. VAF reads that header only from a loopback peer and takes the rightmost hop that is not this machine, so `$proxy_add_x_forwarded_for` is safe as well (whatever a device writes ends up to the left of the address nginx appends), but `$remote_addr` stays the recommendation: one hop, nothing to walk. Never replace nginx with a raw TCP forward (`ssh -R`, socat, a stream block): it writes no header, and VAF then takes every client it carries for the machine itself. This setup is for the LAN or a VPN: VAF refuses public addresses on every path, and exposing it to the public internet is not supported. The `allow`/`deny` lines refuse every other address at nginx's HTTP step: VAF refuses an address it does not admit on every path, pages included, but it learns the address only from `X-Forwarded-For`. They do not stop the TLS handshake, which comes first: an nginx reachable from outside still shows its certificate to anyone, and only a firewall prevents that. Those lines judge the address nginx sees: anything that forwards connections to nginx (a tunnel, a port forward on this machine) must keep the client's own address, or every client it carries arrives as `127.0.0.1`, passes `allow 127.0.0.1` and is named `127.0.0.1` to VAF as well. Never expose this server publicly; it is for the LAN and the VPN only.

---

## Starting / Reloading Nginx

- **Windows:** Nginx folder e.g. `C:\nginx`, adjust the configuration, then:
  ```text
  nginx.exe
  ```
  After changes: `nginx.exe -s reload`
- **Linux/macOS:**
  ```bash
  sudo nginx -t && sudo systemctl reload nginx
  ```

---

## Usage

| Where           | URL                          |
|-----------------|------------------------------|
| Same PC         | `http://localhost:8001` (`:8005` with TLS on) |
| Other devices   | `https://192.168.2.114` (or your IP, port 443) |

The web interface detects access over port 443 and uses the same origin for the API and WebSocket (`/api/`, `/ws`), so Nginx forwards everything correctly.

---

## Troubleshooting

- **502 Bad Gateway:** VAF (Tray) must be running, with its backend channel on 8005 (TLS on in VAF) or 8001.
- **403 "Request from another web origin refused":** the forwarding headers above are missing, or `Host` carries a DNS name. See "Why these forwarding headers".
- **WebSocket closes immediately:** Make sure the `location /ws` block with `Upgrade` and `Connection` is present.
- **Certificate warning:** install the authority of the certificate nginx serves (`ssl_certificate` in its configuration) on the device. When that is VAF's own pair, it is VAF's authority: compare its fingerprint with `vaf server ca`. For any other certificate, compare its authority's fingerprint with what that authority's operator gives you by a channel of its own; `vaf server ca` names VAF's authority, not that one. Clicking past the warning encrypts to whoever answered. See [NETWORK_FEATURES.md](NETWORK_FEATURES.md#eliminating-browser-warnings).
