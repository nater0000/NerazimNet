# NerazimNet CLI & config-based deploys — spec

Status: **spec → implementation**. Target: v0.6.0.

## 1. Goal

Two power-user surfaces, one delivery:

- **`nn` — a command-line interface** to everything the GUI does: list/start/stop
  tunnels, list/provision servers, apply config, export backups.
- **Config-based deploys** — a declarative `nerazimnet.toml` describing servers
  and tunnels; `nn apply` converges the encrypted store toward it.

Both are thin wrappers over existing managers — the architecture already
converges (DaemonRunner reconciles `frpc_*.toml` files on disk), so no daemon
IPC channel is needed.

## 2. CLI shape

Separate console entry point, same package:

```toml
[project.scripts]
nn = "nerazimnet.cli:main"   # flat src/ mapped to the `nerazimnet` package
```

`argparse` only (stdlib) — no click/typer dependency; the project deliberately
stays dependency-light for PyInstaller bundling. The frozen Windows build gets
`NerazimNet.exe --cli ...` handling too, but the canonical interface is `nn`
for source/pip installs.

```
nn status [--json]                     # daemon + per-tunnel rollup
nn tunnels list [--json]               # table shows an 8-char ID column
nn tunnels start <name|id> [--all]
nn tunnels stop  <name|id> [--all]
nn tunnels log   <name|id> [--lines N]
nn servers list [--json]
nn servers provision <name|id> [--user U] [--email E] [--admin-pass P]
nn servers sync <name|id>            # push tunnel routes to nginx (key auth)
nn apply <file.toml> [--prune] [--dry-run] [--skip-routes] [--json]
nn export <out.zip>                  # encrypted backup, same as Settings
nn auth login|logout|status          # OS keychain for the master password
nn version
```

`list`/`start`/`stop`/`log` also work unqualified (`nn start x` ≡
`nn tunnels start x`). `<name|id>` accepts a hostname, full id, or any
unambiguous id prefix — the 8-char ID column in `list` is a valid prefix,
full ids via `--json`. git-style `help` works anywhere a subcommand is
expected: `nn help`, `nn help tunnels start`, `nn tunnels help`.

Global flags: `--json` (machine output everywhere), `--quiet`, `--verbose`,
`-V/--version`, `--config-dir <path>` (override app-data dir — dev/CI use).

Exit codes: `0` ok, `1` failure, `2` usage/arg error, `3` locked-store
(couldn't decrypt — see §4), `4` partial success (e.g. some tunnels failed
to start).

## 3. Config-file schema

Plain TOML mirroring `ConfigManager` object fields — `[[server]]`/`[[tunnel]]`
arrays of tables. Names (`server.name`, `tunnel.hostname`) are the stable
identity keys for upsert matching:

```toml
# nerazimnet.toml
version = 1                        # schema version for forward-compat

[[server]]
name = "vps-01"
ip_address = "203.0.113.10"        # alias: ip
admin_user = "admin"
certbot_email = "ops@example.com"
transport = "quic"                 # auto | quic | tcp | websocket
# is_provisioned = true            # mark manually-configured (skips Setup)
# provision = true                 # run provisioning on apply (prompts for admin pass)

[[tunnel]]
hostname = "app.example.com"       # alias: name
server = "vps-01"                  # server name (or store id)
route_type = "tunnel"              # tunnel | wildcard | local
remote_port = 31116                # omit for next-free allocation (same rule as GUI)
local_destination = "127.0.0.1:3000"   # host:port on the client device
client = "this"                    # "this" | device name | device id
started = true                     # adds this device to auto-start + starts now
auth_user = "site"
auth_password = "${NN_SITE_PASS}"  # ${ENV} interpolation — secrets stay out of the file
allowed_ips = "203.0.113.7, 10.0.0.0/8"   # comma string or TOML array
rate_limit = "10r/s"               # or bare number → reqs/sec
max_upload_size = "100m"           # 10m | 100m | 1g | 0 (unlimited)
proxy_timeout = 300                # seconds, 1-86400
extra_ports = "raw:31120:192.168.1.5:22, tcp:8080-8085:10.0.0.9:8080-8085"
```

Field semantics match the GUI dialogs exactly — every `[[proxies]]` stanza
is TCP; `hostname` is an nginx route on the VPS, `route_type = "local"`
means "service on the VPS itself" (no frpc proxy, remote_port is the VPS
app port), `"wildcard"` requires a `*.domain` hostname. `started` only
controls **this** device's membership in `auto_start_on_device_ids` —
other devices' auto-start entries are preserved on update.

**Secrets interpolation**: `${ENV_VAR}` references are resolved from the
environment *at apply time* — values land in the encrypted store; the TOML
file itself never carries secrets. `${keyring:service/name}` is also
supported via the keyring lookup (§4).

**Apply semantics** (upsert + explicit prune — user choice #3):

- Default: **upsert only**. Objects in the file are created/updated; objects
  absent from the file are left alone. Safe to run repeatedly and alongside
  the GUI.
- `--prune`: objects existing in the store but absent from the file are
  deleted (after stopping their tunnels). Makes the file authoritative.
- `--dry-run`: prints the diff (add/update/unchanged/delete) without writing.
- Matching: by `name` — names in the file must be unique per type.
- Idempotent: unchanged objects produce no writes, no frpc reload.

## 4. Secrets resolution (user choice #1: env + keychain)

The store needs the master password to open. Resolution chain for `nn`:

1. **`NN_PASSWORD` env var** — headless/CI; zero interaction.
2. **OS keychain** (`keyring` lib, service `nerazimnet`, account `master`)
   — populated by `nn auth login` (or by the GUI unlock if we later persist
   on opt-in). Windows Credential Manager / macOS Keychain / SecretService.
3. **Interactive prompt** (`getpass`) — TTY only.

**Regressions/limitations** (user's question — researched):

- **Linux headless caveat**: `keyring` needs D-Bus Secret Service — absent on
  typical servers/containers → falls through to env/prompt cleanly. Not a
  regression, just a documented fallback.
- **Env var exposure**: `NN_PASSWORD` is visible in `/proc/*/environ` and
  shell history — standard tradeoff; doc it, don't print it, accept it.
- **cmd quoting trap**: `set NN_PASSWORD="my pass"` embeds the quotes in
  the value (correct: `set "NN_PASSWORD=my pass"`). Spaces otherwise need
  no escaping. On a failed unlock from an env-sourced password that
  begins/ends with `"`, `nn` prints a hint — values are never mutated,
  so passwords containing genuine quotes still work.
- **Keychain prompts**: first CLI access per login session may trigger an OS
  "allow access" dialog on macOS/KDE — one-time per item.
- **`keyring` dep**: +1 runtime dep (pure Python, no native compile on
  Win/mac; Linux needs `secretstorage`+dbus already present on desktops).
- No GUI change; the chain only lives in `nn`.

## 5. Implementation map

| Piece | Where | Notes |
|---|---|---|
| Entry + commands | `src/cli.py` | argparse tree, `--json` everywhere |
| Secrets chain | `src/utils/secrets.py` | env → keyring → getpass |
| Apply engine | `src/controllers/configfile.py` | TOML load, schema v1, diff+upsert/prune |
| Provision path | reuse `ServerProvisioner` | fabric already a dep — headless SSH works |
| Status data | `TunnelManager.get_tunnel_statuses` + daemon pidfile | no new IPC |
| frpc status | existing webServer admin API | already used for live status |
| Entry point | `pyproject.toml [project.scripts]` | `nn` on PATH after pip install |
| Frozen builds | `main.py` `--cli` passthrough | same argparse, `NerazimNet.exe --cli` |
| Tests | `tests/test_cli.py`, `test_configfile.py` | managers already injectable |

## 6. Non-goals (v0.6.0)

- Editing tunnels via flags (`nn tunnels add --subdomain x ...`) — `apply`
  covers declarative changes; flag-forms later if wanted.
- Remote control of *other* devices — `nn` operates on the local store only;
  cross-device propagation already happens via Syncthing.
- Daemon management (`nn daemon start/stop`) — OS services already own it.

## 7. Decisions log

- 2026-12-15 — Secrets: env + keychain chain (user). Headless-Linux caveat
  documented; no regression paths touch the GUI.
- 2026-12-15 — Apply: upsert default + `--prune` opt-in (user), `--dry-run`
  always available as the safe preview.
- 2026-12-15 — Separate `nn` console script (user); argparse over click to
  keep the frozen bundle lean.
- 2026-12-15 — Output: human table + `--json` everywhere (user).
- 2026-12-19 — **Shared desired state**: GUI and `nn` are concurrent
  writers of `frp/desired.json`. TunnelManager now merges disk state with
  per-process start/stop deltas on every reconcile (deltas consumed on
  successful write; last-writer-wins per tunnel). Without this, a running
  GUI's reconcile would delete tomls `nn` had just started.
- 2026-12-19 — **Frozen `--cli` console**: the exe is `--windowed`, so the
  `--cli` path attaches to the parent console (`AttachConsole` + `CONOUT$`)
  on Windows. `nn` via pip remains the canonical interface — a windowed
  process doesn't block the shell, so output can interleave with the
  prompt. keyring's backend plugins are collected automatically by
  PyInstaller's `hook-keyring` (entry-point metadata + submodules).
- 2026-12-19 — Verbosity: `-v`/`--verbose` (DEBUG) / `-q`/`--quiet`
  (errors-only) tune the stderr log handler; the file log stays DEBUG.
