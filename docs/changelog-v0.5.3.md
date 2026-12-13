# NerazimNet v0.5.3

## Fixes

- **Installer now offers "Launch NerazimNet when you sign in"** — checked
  by default on fresh installs (`checkedonce`, so upgrades don't re-force
  it). Registers the app under
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` and removes the
  entry on uninstall. Previously the installer had no auto-start
  mechanism at all.
- **Sidebar highlights the active view.** The Tunnels/Servers/Settings/
  History/Debug button for the page you're on now gets an accent fill
  (with a matching hover shade) instead of looking identical to every
  inactive button.

## Version

- Bumped to 0.5.3.
