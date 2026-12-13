# NerazimNet iOS — path to a companion app

Status: **Phase 1 shipped (plugin WebDAV transport); iOS skeleton built, unsigned.**
Interim solution (Option A: Synctrain) is live. Last updated: 2026-12-13.

## 1. Goal

Two horizons:

- **Now**: private Notepad++ ↔ iPhone notes sync (the `NppIphoneSync` plugin use
  case). Solved today via Synctrain + a dedicated Syncthing instance — no Apple
  Developer account, no custom iOS code.
- **Later**: a **NerazimNet iOS companion app** — initially a notes/file client,
  growing into a mobile front-end for the whole NerazimNet stack (tunnels,
  internal services, device mesh).

## 2. Interim solution in place (Option A)

- Dedicated Syncthing v2.0.16 instance on this PC
  (`--home %APPDATA%\NppSync-syncthing`, GUI `127.0.0.1:18385`) sharing
  `C:\Users\nates\Sync\NppSync` — this is the plugin's `remote_dir`.
- iPhone: **Synctrain** (free, OSS, MPL-2.0) joins the share; files surface in
  the Files app via its File Provider → edit in Runestone etc.
- Known limits (inherent to iOS, not fixable): Synctrain syncs only while the
  app is open or during iOS-granted background windows.
- Optional: expose the PC's Syncthing listen port (22000) as a `raw:` L4
  service port through a NerazimNet tunnel → phone reaches it via the VPS,
  bypassing Syncthing public discovery/relays.

## 3. Scope ladder for the app

| Level | Capability | Notes |
|---|---|---|
| L0 | Notes sync client | The use case that started this. Live file access/editing. |
| L1 | NerazimNet-aware node | Reads device/tunnel endpoints; auto-configures routes to internal services. |
| L2 | Service browser | Reach internal HTTP services through FRP endpoints (TLS+auth already provisioned). |
| L3 | Management | Start/stop tunnels, view status/logs, receive alerts. |

Design for L2–L3 from day one; ship L0 first.

## 4. Hard requirements (the unavoidable costs)

| Requirement | Reality |
|---|---|
| Apple Developer Program | **$99/yr** — needed for anything beyond free signing. Buys 1-year certs, ad-hoc distribution to registered devices, and **TestFlight** (your own devices as "internal testers" → no App Review at all). |
| Free Apple ID signing | Apps expire **every 7 days** — disqualifying for a sync tool. (AltStore can auto-refresh over Wi-Fi, but it's fragile.) |
| macOS + Xcode | Required to build. Options: own/borrowed Mac, **GitHub Actions `macos` runner** (works fine for CI builds of a private repo), or a cloud-Mac rental. No Windows/iOS toolchain escape hatch exists. |

## 5. Architecture decision — pick the sync core

| Option | How | Pros | Cons |
|---|---|---|---|
| **A. WebDAV/HTTPS client** (recommended for L0) | iOS app talks WebDAV to an endpoint exposed via a NerazimNet tunnel (VPS Nginx → FRP → PC `dufs`/nginx-dav). | Simplest possible app (document browser + editor). Reuses existing provisioning: TLS cert, basic-auth, IP allowlist. Live access, no replicas, no conflicts. | Requires connectivity; no offline copy (mitigate with per-file offline pin). |
| **B. Embedded Syncthing core** | gomobile-build syncthing into the app — the proven Möbius Sync / Synctrain architecture. **SushitrainCore is MPL-2.0 and reusable directly.** | Offline-first; P2P; same transport as Option A today. | Heaviest app-side complexity (File Provider ext., BGTasks, storage mgmt). Same iOS background limits as Synctrain. |
| **C. Custom sync protocol** | Roll our own over HTTPS. | Full control. | Re-implementing conflict merge, block sync, resume — strictly worse than A or B. Rejected. |

**Recommendation**: Option **A** for L0/L1 — an app that speaks plain HTTPS to
NerazimNet-provisioned endpoints is a small, shippable project and exercises the
real differentiator (your routing layer). Add Option **B** later only if
offline-first replicas turn out to be needed — and then start from
SushitrainCore rather than a raw gomobile build.

## 6. NerazimNet integration points (already built)

- **Endpoint provisioning**: tunnel routes give TLS termination, Nginx
  basic-auth, IP allowlists, rate limiting — everything an iOS client needs to
  reach a private service over the public internet, already automated.
- **L4 service ports**: `raw:`/`tcp:` extra ports can expose the Syncthing port
  or any other service behind the same hostname.
- **Config mesh**: NerazimNet's own Syncthing share carries the device/tunnel
  config to every paired device — the natural bootstrap channel for a mobile
  companion to learn its endpoints. Caveat: it's encrypted with the master
  password → design needed (device-scoped access token provisioned by the
  desktop app, rather than shipping the master key).
- **Future**: the frpc admin API + SSH automation could back L3 management
  features.

## 7. Phased plan

| Phase | Deliverable | Needs |
|---|---|---|
| 0 | Option A running end-to-end (done: PC side; phone pairing pending) | Synctrain install + pair |
| 1 | ~~`WebDavStore` backend in NppIphoneSync~~ — **done 2026-12-13** (`npp-mobile-sync` commit `5d29959`): WinHTTP PROPFIND/GET/PUT/DELETE/MKCOL, `remote_url`/`remote_user`/`remote_pass` (DPAPI at rest), `.nppis_meta` mtime manifest, `webdav_smoke` e2e target verified against dufs | — |
| 1b | dufs/nginx-dav endpoint on the PC fronted by a NerazimNet tunnel | existing software only — dufs binary already in `npp-iphone-sync/tools` (gitignored); needs a tunnel route + auth decision |
| 2 | ~~iOS app skeleton~~ — **done 2026-12-13**: `nerazimnet-ios` repo (local only until pushed); SwiftUI browser/editor + URLSession WebDAV client + Keychain creds; XcodeGen project; **unsigned** `xcodebuild` CI job proves it compiles | dev account for signing/TestFlight |
| 3 | Optional: SushitrainCore integration for offline-first sync | phase 2 |
| 4 | L2/L3 NerazimNet features (service browser, tunnel control) | API surface design |

## 8. Risks & open questions

- **iOS background execution**: any sync model that isn't live-request will hit
  the same BGTasks limits as Synctrain/Möbius. Live-access (WebDAV) sidesteps
  this; offline-replica models don't.
- **File Provider extension**: needed for Files-app integration; meaningful
  extra engineering. V1 can be app-internal documents only.
- **Credentials on device**: use Keychain; prefer scoped per-device tokens over
  shipping the NerazimNet master password.
- **Distribution**: TestFlight internal testers = zero review for personal use.
  Public App Store listing is a separate decision entirely.
- **macOS access**: biggest practical blocker. Decide: buy/borrow hardware vs.
  GitHub Actions macOS runner (pair with fastlane for signing automation).

## 9. Decisions log

- 2026-12-13 — Phase 1 shipped: `WebDavStore` in npp-mobile-sync; mtime model
  via `.nppis_meta` manifest (server Last-Modified recorded at PUT — a changed
  timestamp means remote rewrite). `remote_pass` stored DPAPI-encrypted.
- 2026-12-13 — iOS skeleton lives in separate repo `nerazimnet-ios` (XcodeGen,
  unsigned CI build on `macos-15`). Ceiling without the $99 program account:
  compiles green, can't install.
- 2026-12-10 — Interim: Synctrain (free/OSS) over Möbius Sync ($4.99, closed,
  fewer features, lower rating).
- 2026-12-10 — Deferred: custom iOS app until phases 1–2; not building a
  Syncthing client from scratch — reuse SushitrainCore (MPL-2.0) if/when needed.
