# NerazimNet v0.5.1

UI consistency pass: the Servers page is rebuilt on the same widget-row
architecture as the Tunnels dashboard, plus provider-firewall
documentation.

## Features

- **Servers page rebuilt as widget rows.** The old select-a-row-then-
  click-a-toolbar Treeview is replaced by the dashboard's architecture:
  a shared column spec between the header and every row, striped 36px
  rows, per-cell colors, and real action buttons in each row.
- **Per-row semantic actions.** Each server gets a primary action
  button — 🔧 Provision while "Setup Needed", ↻ Sync Routes once Ready —
  plus a ≡ menu (Provision/Re-run Setup, Sync Routes, Edit, Delete) on
  right-click. Double-click edits; selection, hover highlight and
  per-cell tooltips behave identically to the Tunnels page.
- **Same chrome as Tunnels.** Sortable header columns with drag grips,
  a live filter box, a status summary (`2 ready · 1 need setup`), a
  legend strip, and the same density tiers — compact labels then
  icon-only — as the window narrows. Action columns never shrink.
- **Sync listeners moved off the stock port.** The bundled Syncthing now
  binds its TCP+QUIC sync listeners on 22210+ (first free port) instead
  of the stock 22000 — a coexistence fix for machines that also run
  upstream Syncthing, where whichever instance started second silently
  lost its inbound listener and degraded to outbound/relay-only sync.
  Startup scans for a free port (TCP and QUIC both need it), rewrites
  existing configs before launch, and re-points fresh installs via the
  API. Peers learn the port through discovery, so nothing else needs
  configuring.
- **Provider firewall documentation.** A new readme walkthrough covers
  the *external* firewall layer provisioning can't touch (the IONOS
  panel policy that caused the port-7000 timeouts), with screenshots of
  opening TCP+UDP 7000 in the IONOS Cloud Panel, stale-rule hygiene
  notes, and the equivalent feature names at AWS/Oracle/Hetzner/
  DigitalOcean.

## Fixes

- **List rows now repaint on theme/scale change.** Switching appearance
  mode or UI scale no longer leaves Tunnels/Servers rows with stale
  stripe colors and row heights — the cached layout fingerprint is
  cleared so rows rebuild against the new palette and metrics.
- **Hardened server list rebuild** against server records missing an
  `id` field, and guarded the status summary against configure events
  arriving before the view finishes constructing.
- **Striped + right-click consistency on secondary pages.** The Settings
  device list, History panes, and Debug object list now share the
  same even/odd striping as the widget-row lists, and device removal
  moved to a right-click context menu (Copy Syncthing ID / Remove
  Device) — no more select-then-bottom-button.

## Security

- **Bundled Syncthing bumped to v2.2.0.** Fixes an upstream security
  issue where a trusted peer device could craft requests to receive
  block data recently sent to a different peer and folder, bypassing
  folder separation. Syncthing carries your synced config between
  devices, so this affects a peer on your own cluster.

