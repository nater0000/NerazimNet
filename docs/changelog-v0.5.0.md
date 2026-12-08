# NerazimNet v0.5.0

Health visibility and edge control: the deferred v0.3.0 feature set,
rebuilt on the v0.4.x dashboard architecture, plus foreign-route
discovery and DPI-correct UI scaling.

## Features

- **Native frpc health checks.** Every TCP proxy (main route, extra
  ports, port ranges) gets `[proxies.healthCheck]`. When the local
  service stops listening, the row shows a distinct amber
  `Connected (local port N not listening)` warning and the remote port
  is released until the service comes back.
- **End-to-end route health.** A periodic HTTPS HEAD through each
  route's public hostname exercises the whole chain (DNS → Nginx →
  frps → frpc → local service). Live latency shows in the status line
  (`Connected (142 ms)`), along with connection counts and frpc drop
  counts.
- **Edge-path status color.** Tunnel up and local service fine but the
  *public* path broken (Nginx 502, DNS, TLS) now gets its own orange
  "public route" status — split from the amber local-service warning so
  you can tell which side is failing.
- **Wildcard Ingress route type.** `*.lab.example.com` routes every
  subdomain to one local reverse proxy (Traefik/Caddy/Nginx) with the
  `Host` header preserved. Without a wildcard TLS cert the route serves
  plain HTTP; a new `cert-name` subcommand on the scoped certbot wrapper
  discovers covering wildcard cert lineages (DNS-01) and enables
  HTTPS automatically.
- **Per-tunnel edge controls.** Max Upload Size (`client_max_body_size`
  — fixes 413s on large uploads), Proxy Timeout (`proxy_read_timeout`
  for LLM streams/long exports), and Basic Auth (apr1-md5 htpasswd —
  pure-Python generator verified against openssl vectors) alongside the
  existing Allowed IPs and Rate Limit.
- **Opt-in Cloudflare DNS sync.** Paste an API token in Settings → DNS
  and saving a route auto-creates its A record (including `*.`
  wildcards). Existing records are never modified; no token = fully
  manual DNS exactly as before.
- **Foreign route discovery.** Route sync now enumerates unmanaged
  nginx configs on the VPS; the dashboard shows them as a read-only
  "discovered routes" section so hand-made routes are visible without
  being managed.
- **Fail loudly on unprovisioned servers.** Starting a tunnel against a
  VPS that was never provisioned now refuses with a clear message
  instead of retrying a dead port forever. Provisioning ends with a
  post-install verification: frps must listen on 7000/tcp+udp, and an
  external reachability check prints provider-firewall guidance
  (IONOS/AWS/Oracle) when the provider's edge firewall drops it.
- **Distinct stopped/disabled states.** Stopped, unmanaged-by-this-
  device, and managed-by-another-device rows are visually distinct.
- **DPI-aware UI scale.** `tk scaling` is normalized to a fixed 96-DPI
  baseline so "100%" is identical density on every display instead of
  inheriting the OS autodetect. The setting is now stored per-device
  (it previously synced across machines via Syncthing), and the range
  extends to 75%–200%.

## Fixes

- **Action buttons stay full-size.** Elastic columns absorb window
  shrink instead of squeezing the toggle/menu chips.

## Upgrade notes

- No config migration needed — all new tunnel fields are optional and
  existing routes sync unchanged.
- If you enable Cloudflare DNS sync, the token only needs Zone.DNS
  edit permission.
- Wildcard Ingress routes need a wildcard cert for HTTPS: a DNS-01
  certbot cert covering `*.domain` (discovered automatically via the
  `cert-name` wrapper).
