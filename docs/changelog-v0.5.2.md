# NerazimNet v0.5.2

## Fixes

- **Sync-listener port scan runs after zombie cleanup.** An orphaned
  Syncthing left over from a crashed run could still hold the preferred
  22210+ port when the free-port scan ran, forcing the listener onto a
  different port than usual. The scan now runs after the
  orphaned-process cleanup so the port stays stable across restarts.
- **Bundled syncthing.exe updated to v2.2.0** (the binary itself — the
  version bump landed in v0.5.1 but still shipped the old executable).

## Version

- Bumped to 0.5.2.
