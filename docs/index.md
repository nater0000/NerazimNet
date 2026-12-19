---
layout: home

hero:
  name: NerazimNet
  text: Your services, reachable from anywhere
  tagline: Secure reverse tunnel manager for Windows, macOS, and Linux — provision a VPS in one click and expose local services over QUIC with FRP.
  image:
    src: /logo.png
    alt: NerazimNet
  actions:
    - theme: brand
      text: Get started
      link: /guide/getting-started
    - theme: alt
      text: Download v0.5.3
      link: https://github.com/nater0000/nerazimnet/releases/latest
    - theme: alt
      text: GitHub
      link: https://github.com/nater0000/nerazimnet

features:
  - icon: ⚡
    title: One-click server provisioning
    details: Point NerazimNet at a fresh Linux VPS and it installs frps (QUIC), Nginx, Certbot, an admin SSH key, and firewall rules — the whole edge in one step.
  - icon: 🔀
    title: FRP/QUIC tunnels
    details: A single frpc daemon carries every tunnel — HTTP subdomains, raw TCP ports, even the VPS's own services. Live status via the frpc admin API.
  - icon: 🔄
    title: Multi-device sync
    details: A bundled Syncthing instance keeps your encrypted config identical on every machine — pair devices either direction with invites.
  - icon: 🛡️
    title: Encrypted at rest
    details: Master-password encryption with a recovery key, session auto-lock, and exponential-backoff unlock throttling.
  - icon: 🎨
    title: Scalable, themed UI
    details: Dark and light themes plus a 75–200% UI scale that follows your display DPI — lists, dialogs, and sidebar all resize consistently.
  - icon: 🔔
    title: Tray + notifications
    details: Lives quietly in the system tray and alerts you when a tunnel drops and when it reconnects.
---

## How it works

Set up one (or more) VPS as the router, make DNS records point at it, and
NerazimNet handles the rest — frps + Nginx provisioning on the VPS, a single
outbound QUIC tunnel from your PC, and TLS/auth at the edge. Nothing listens
on your machine; services only become reachable through the tunnel your PC
already dialed.

<div class="diagram">
  <img :src="withBase(isDark ? '/architecture-dark.svg' : '/architecture.svg')"
       alt="NerazimNet architecture — local PC tunnels out to a VPS router; clients reach it over HTTPS">
</div>

<script setup>
import { withBase, useData } from 'vitepress'
const { isDark } = useData()
</script>

::: tip Why a VPS and not just port-forwarding?
No router access, no CGNAT problems, no inbound ports on your network, and a
stable public IP that outlives reinstalls — plus TLS certs, basic-auth, and
IP allowlists already automated at the edge.
:::
