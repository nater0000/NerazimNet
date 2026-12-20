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

## Version

- Bumped to 0.6.0.
