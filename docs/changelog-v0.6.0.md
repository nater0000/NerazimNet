# NerazimNet v0.6.0

## New

- **`nn` — a command-line interface.** `pip install` (or
  `python src/cli.py` / `NerazimNet.exe --cli …`) exposes everything the
  GUI does headlessly:
  - `nn status` / `nn tunnels list|start|stop|log` /
    `nn servers list|provision|sync`
  - `nn export <out.zip>` — same encrypted backup as Settings
  - `nn version`, `--json` output everywhere
  - `nn auth login|logout|status` — store the master password in the OS
    keychain (Windows Credential Manager / macOS Keychain /
    Secret Service) for prompt-free use
  - Master password resolves `NN_PASSWORD` → OS keychain → interactive
    prompt. `--config-dir`/`NN_CONFIG_DIR` overrides the app-data dir.

- **Config-based deploys.** `nn apply nerazimnet.toml` converges the
  store to a declarative TOML file — servers and tunnels upserted by
  name, `${ENV_VAR}` interpolation keeps secrets out of the file,
  `--dry-run` previews changes, `--prune` deletes objects absent from
  the file, `started = true` starts tunnels on this device.
  Schema + semantics: `docs/cli-and-config-deploys.md`.

## Fixes

- **Concurrent desired-state writes** — `TunnelManager` reconciles now
  merge `frp/desired.json` with the process's own start/stop deltas, so a
  running GUI and `nn tunnels start/stop` no longer clobber each other
  (previously one side's reconcile could delete the other's frpc config).
  **Upgrade note:** a pre-0.6.0 GUI or daemon process still uses the old
  in-memory model and will resurrect tunnels that `nn` stops — restart
  all NerazimNet processes after upgrading before using `nn start/stop`.
- **Daemon ensure probes schtasks while already running** —
  `ensure_daemon_running` checked the pidfile only after attempting task
  registration, so on machines where `schtasks /Create` is denied, routine
  ops (e.g. `nn tunnels stop`) logged `schtasks create failed: Access is
  denied` and churned the Run-key fallback. The pidfile is checked first
  now; task registration only happens when the daemon actually needs a
  spawn.
- **Package name collision** — the flat `src/` layout used to install as
  top-level `src`/`utils`/`controllers` packages, colliding with any other
  same-layout install (e.g. NydusNet); it now installs namespaced as
  `nerazimnet` (`nn = nerazimnet.cli:main`).

## CLI UX

- `nn start|stop|list|log` — tunnel verbs work unqualified.
- `nn help [cmd [sub]]` / `nn <group> help [sub]` — git-style help
  pseudo-command; `-V/--version` flag.
- `nn tunnels list` / `nn servers list` show an 8-char ID column (usable
  directly as an id-prefix argument; full ids via `--json`).
- `nn start`/`stop` with neither a name nor `--all` exits with a clear
  usage error instead of a `TypeError` traceback.

## Version

- Bumped to 0.6.0.
