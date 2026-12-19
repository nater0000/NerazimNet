# Getting started

From installer to a live public URL for a local service in about five minutes.

## What you need

- **A local service** to expose — anything listening on your machine:
  a dev server, a game server, a self-hosted app, SSH, a file share.
- **One Linux VPS** — any provider, fresh install is fine; NerazimNet
  provisions everything else on it. Cheapest tier works (it only routes).
- **A domain** you can point DNS records at — or a subdomain off a domain
  you already own. That's how clients find the VPS.
- **A PC** running Windows, macOS, or Linux — that's where NerazimNet lives.

::: info In one sentence
Your PC tunnels *out* to the VPS over QUIC; the public hits the VPS over
HTTPS and gets proxied back through that same tunnel. Your firewall stays
fully closed.
:::

## 1. Install

Grab the package for your platform from the
[latest release](https://github.com/nater0000/nerazimnet/releases/latest).

- **Windows** — run `NerazimNet_Installer_*.exe` and follow the wizard. The
  *"Launch NerazimNet when you sign in"* task is checked by default.
- **macOS** — unzip `NerazimNet_macOS.zip` and move the app to Applications.
  It isn't notarized, so first launch needs right-click → **Open**, or
  `xattr -dr com.apple.quarantine /Applications/NerazimNet.app`.
- **Linux** — extract `NerazimNet_Linux.tar.gz` and run the `NerazimNet`
  binary.

## 2. First-time setup

On first launch the app walks you through:

1. **Create a master password** — encrypts your whole config store.
2. **Services init** — the bundled Syncthing daemon starts (on Windows,
   allow the Defender firewall prompt; **Settings → Devices → "Fix Firewall
   Access"** can recreate the rules later).
3. **Save your recovery key** — the *only* way back in if you forget the
   master password.

<img src="../images/setup-03.png" alt="Save recovery key" width="320">

## 3. Provision a server

You need one Linux VPS (any provider) reachable by SSH.

1. **Servers → Add Server**: hostname/IP, SSH user + port, and how you'll
   authenticate.
2. Click **Provision** on the server row. NerazimNet installs and configures
   **frps** over QUIC, Nginx, Certbot, an admin SSH key, and the host
   firewall (UFW).
3. The row flips to **Ready** once provisioning finishes.

::: warning External provider firewall
If provisioning or tunnels time out on custom ports, the provider's *panel*
firewall is probably blocking them — it sits outside the VM, so UFW can't
touch it. Open the ports there too (e.g. IONOS: *Infrastructure → Network →
Firewall Policies*). The [manual](../readme#provider-firewall-external-network-firewall)
has an IONOS screenshot walkthrough.
:::

## 4. Create a tunnel

1. **Tunnels → Add Tunnel**.
2. Pick the server, a subdomain (or raw TCP port), and the local
   `host:port` to expose.
3. Press **Start** — the row goes ✓ Live and the public URL works
   immediately.

<img src="../images/tunnels-01.png" alt="Tunnels dashboard" width="640">

That's it — the same daemon keeps every tunnel alive, reconnects
automatically, and notifies you if one drops.

## Next steps

- [User manual](../readme) — provisioning internals, settings tabs,
  sync pairing, history & debug views, architecture.
- [iOS companion app](../ios-companion-app) — the in-progress mobile
  companion.
