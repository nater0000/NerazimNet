# v0.6.1 — Patch

Dashboard and route-health polish on top of the 0.6.0 CLI release.

## Fixes

- **`Status refresh failed: 'edge'` on the dashboard** — the status
  summary counter didn't know the `warning`/`edge` status keys, so any
  tunnel whose public route check failed (e.g. nginx 502 while a local
  backend is down) crashed the refresh loop with a `KeyError` every
  poll. The row still painted; the summary just went stale and spammed
  the log.
- **Route-health probe no longer follows redirects** — a 30x response
  already proves the whole chain (DNS → nginx → frps → frpc → service)
  is alive; following it into app routes that may 405 HEAD requests
  added noise to backend logs. One request per probe now, same health
  semantics.
