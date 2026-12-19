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
