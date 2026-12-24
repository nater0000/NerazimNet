"""nn — NerazimNet command-line interface.

Thin wrapper over the same ConfigManager / TunnelManager /
ServerProvisioner the GUI uses, minus Tk. Desired tunnel state is
reconciled onto frpc_*.toml files; the OS service (DaemonRunner) owns
frpc processes, so no daemon IPC is needed.

Secrets: master password resolves NN_PASSWORD env → OS keychain
(`nn auth login`) → getpass prompt. See docs/cli-and-config-deploys.md.
"""
import argparse
import getpass
import json
import logging
import os
import platform
import re
import secrets as _secrets
import sys
import zipfile
import xml.etree.ElementTree as ET

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from controllers import configfile
from controllers.config_manager import ConfigManager
from controllers.server_provisioner import ServerProvisioner
from controllers.tunnel_manager import TunnelManager
from utils import secrets as nn_secrets
from utils.crypto import CryptoManager
from utils.logger import setup_logger
from utils.paths import get_app_data_dir
from utils.version import get_frp_version, get_version

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2
EXIT_LOCKED = 3
EXIT_PARTIAL = 4


# ------------------------------------------------------------------
# Headless controller shim — the interface managers expect from app.py
# ------------------------------------------------------------------

class CliController:
    def __init__(self):
        self.config_manager = None
        self.tunnel_manager = None
        self.crypto_manager = CryptoManager()
        self._device_id = None

    # --- config store passthroughs ---
    def get_object_by_id(self, obj_id):
        return self.config_manager.get_object_by_id(obj_id)

    def get_tunnels(self):
        return self.config_manager.get_tunnels()

    def get_servers(self):
        return self.config_manager.get_servers()

    def get_clients(self):
        return self.config_manager.get_clients()

    def get_server_name(self, server_id):
        return self.config_manager.get_server_name(server_id)

    def get_client_name(self, client_id):
        return self.config_manager.get_client_name(client_id)

    def get_automation_credentials(self):
        return self.config_manager.get_automation_credentials()

    def save_object(self, obj_id, data):
        self.config_manager.update_object(obj_id, data)

    def add_object(self, obj_type, data):
        return self.config_manager.add_object(obj_type, data)

    def delete_object(self, obj_id):
        self.config_manager.delete_object(obj_id)

    def save_automation_credentials(self, private_key_path, public_key_path,
                                    passphrase=None):
        self.config_manager.save_or_update_automation_credentials(
            private_key_path, public_key_path, passphrase)

    def get_automation_public_key(self):
        creds = self.get_automation_credentials()
        path = creds.get('ssh_public_key_path') if creds else None
        if not path or not os.path.exists(path):
            return None
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return f.read().strip()
        except OSError:
            return None

    def get_or_create_frp_token(self):
        return self.config_manager.get_or_create_frp_token()

    def generate_ssh_key_pair(self):
        try:
            return self.crypto_manager.generate_ssh_key_pair(
                passphrase=_secrets.token_urlsafe(18))
        except Exception as e:
            logging.error(f"SSH key generation failed: {e}", exc_info=True)
            return None

    # --- environment ---
    def get_my_device_id(self):
        """Local syncthing device id, parsed from config.xml — no API needed."""
        if self._device_id:
            return self._device_id
        cfg = os.path.join(get_app_data_dir(), 'syncthing_config', 'config.xml')
        try:
            root = ET.parse(cfg).getroot()
            for dev in root.findall('device'):
                if dev.get('id'):
                    self._device_id = dev.get('id')
                    break
            if not self._device_id:
                for dev in root.findall('.//device'):
                    if dev.get('id'):
                        self._device_id = dev.get('id')
                        break
        except (OSError, ET.ParseError) as e:
            logging.debug(f"could not read device id from {cfg}: {e}")
        return self._device_id

    def get_my_device_name(self):
        return os.getenv('COMPUTERNAME') or platform.node() or 'My Device'

    # --- GUI stubs ---
    def after(self, _ms, fn, *args, **kwargs):
        return fn(*args, **kwargs)

    def refresh_dashboard(self):
        pass

    def show_notification(self, title, message):
        print(f"{title}: {message}")

    def show_error(self, title, message=None):
        print(f"{title}: {message or ''}", file=sys.stderr)

    def notify_config_divergence(self, names):
        print(f"warning: sync-conflict files detected for: {', '.join(names)}",
              file=sys.stderr)

    # --- tunnel manager passthroughs ---
    def start_tunnel(self, tunnel_id):
        return self.tunnel_manager.start_tunnel(tunnel_id)

    def stop_tunnel(self, tunnel_id):
        self.tunnel_manager.stop_tunnel(tunnel_id)

    def get_tunnel_statuses(self):
        return self.tunnel_manager.get_tunnel_statuses()

    def get_tunnel_log(self, tunnel_id):
        return self.tunnel_manager.get_tunnel_log(tunnel_id)


# ------------------------------------------------------------------
# Context / helpers
# ------------------------------------------------------------------

def _build_context(args, need_tunnels=False):
    """Unlocks the store and returns (controller, config_manager, tunnel_manager).
    Exits EXIT_LOCKED when no password resolves."""
    ctrl = CliController()
    cm = ConfigManager(ctrl)
    ctrl.config_manager = cm

    first_run = not os.path.exists(cm.check_file)
    prompt = "Create a master password: " if first_run else "Master password: "
    password = nn_secrets.resolve_password(prompt_text=prompt)
    if not password:
        print("error: locked store — set NN_PASSWORD, run `nn auth login`, "
              "or use an interactive shell.", file=sys.stderr)
        raise SystemExit(EXIT_LOCKED)
    ok, recovery_key = cm.unlock_with_password(password)
    if not ok:
        print("error: wrong master password." + _env_quote_hint(), file=sys.stderr)
        raise SystemExit(EXIT_LOCKED)
    if recovery_key:
        print(f"New store initialized. Recovery key (keep it safe): {recovery_key}")

    tm = None
    if need_tunnels:
        tm = TunnelManager(ctrl, start_monitor=False)
        ctrl.tunnel_manager = tm
    return ctrl, cm, tm


def _env_quote_hint() -> str:
    """On failed unlocks: cmd `set VAR="..."` keeps the quotes inside the
    value — a password that looks right in the shell is silently wrong.
    Correct cmd form: set "VAR=value" (quotes around the whole assignment)."""
    env_pw = os.environ.get(nn_secrets.ENV_PASSWORD, '')
    if env_pw != env_pw.strip('"'):
        return ('\n  note: NN_PASSWORD contains literal quote characters —\n'
                '  cmd `set VAR="..."` embeds them. Use '
                '`set "VAR=my pass"` or no quotes.')
    return ''


def _resolve_tunnel(cm, ref):
    """Tunnel by hostname or id prefix. Returns (tunnel, error)."""
    tunnels = cm.get_tunnels()
    exact = [t for t in tunnels if t.get('hostname') == ref or t.get('id') == ref]
    if not exact:
        exact = [t for t in tunnels if t.get('id', '').startswith(ref)]
    if len(exact) == 1:
        return exact[0], None
    if len(exact) > 1:
        return None, f"ambiguous reference '{ref}' matches {len(exact)} tunnels"
    return None, f"no tunnel matching '{ref}'"


def _resolve_server(cm, ref):
    servers = cm.get_servers()
    exact = [s for s in servers if s.get('name') == ref or s.get('id') == ref]
    if not exact:
        exact = [s for s in servers if s.get('id', '').startswith(ref)]
    if len(exact) == 1:
        return exact[0], None
    if len(exact) > 1:
        return None, f"ambiguous reference '{ref}' matches {len(exact)} servers"
    return None, f"no server matching '{ref}'"


def _daemon_pid_alive():
    pid_path = os.path.join(get_app_data_dir(), 'daemon.pid')
    try:
        with open(pid_path, 'r', encoding='utf-8') as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return False, None
    if pid <= 0:
        return False, pid
    if sys.platform == 'win32':
        import subprocess
        try:
            out = subprocess.run(
                ['tasklist', '/FI', f'PID eq {pid}', '/NH', '/FO', 'CSV'],
                capture_output=True, text=True, timeout=5).stdout
            return (f'"{pid}"' in out), pid
        except (OSError, subprocess.SubprocessError):
            return False, pid
    try:
        os.kill(pid, 0)
        return True, pid
    except OSError:
        return False, pid


def _tunnel_row(t, statuses, server_names):
    st = statuses.get(t['id'], {})
    state = st.get('message') or st.get('status') or 'Stopped'
    return {
        'id': t['id'],
        'hostname': t.get('hostname', ''),
        'server': server_names.get(t.get('server_id'), t.get('server_id', '')),
        'route_type': t.get('route_type', 'tunnel'),
        'remote_port': t.get('remote_port', ''),
        'local_destination': t.get('local_destination', ''),
        'status': st.get('status', 'stopped'),
        'message': state,
    }


def _print_table(rows, columns):
    widths = [max(len(h), *(len(str(r.get(k, ''))) for r in rows))
              for k, h in columns] if rows else [len(h) for _, h in columns]
    header = '  '.join(h.ljust(w) for (_, h), w in zip(columns, widths))
    print(header)
    print('  '.join('-' * w for w in widths))
    for r in rows:
        print('  '.join(str(r.get(k, '')).ljust(w)
                        for (k, _), w in zip(columns, widths)))


# ------------------------------------------------------------------
# Commands
# ------------------------------------------------------------------

def cmd_status(args):
    ctrl, cm, tm = _build_context(args, need_tunnels=True)
    alive, pid = _daemon_pid_alive()
    tm._poll_proxy_statuses()
    statuses = tm.get_tunnel_statuses()
    server_names = {s['id']: s.get('name') or s.get('ip_address')
                    for s in cm.get_servers()}
    tunnels = cm.get_tunnels()
    counts = {}
    for t in tunnels:
        s = statuses.get(t['id'], {}).get('status', 'stopped')
        counts[s] = counts.get(s, 0) + 1
    out = {
        'daemon': {'running': alive, 'pid': pid},
        'version': get_version(),
        'tunnels': counts,
        'servers': len(cm.get_servers()),
        'device_id': ctrl.get_my_device_id(),
    }
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"NerazimNet v{out['version']} · device {out['device_id'] or '?'}")
        print(f"daemon:    {'running (pid ' + str(pid) + ')' if alive else 'not running'}")
        print(f"servers:   {out['servers']}")
        parts = ', '.join(f"{k}: {v}" for k, v in sorted(counts.items()))
        print(f"tunnels:   {len(tunnels)} ({parts or 'none'})")
    return EXIT_OK


def cmd_tunnels_list(args):
    ctrl, cm, tm = _build_context(args, need_tunnels=True)
    tm._poll_proxy_statuses()
    statuses = tm.get_tunnel_statuses()
    server_names = {s['id']: s.get('name') or s.get('ip_address')
                    for s in cm.get_servers()}
    rows = [_tunnel_row(t, statuses, server_names) for t in cm.get_tunnels()]
    if args.json:
        print(json.dumps(rows, indent=2))
    elif rows:
        disp = [dict(r, id=r['id'][:8]) for r in rows]
        _print_table(disp, [('id', 'ID'), ('hostname', 'HOSTNAME'),
                            ('server', 'SERVER'), ('route_type', 'ROUTE'),
                            ('remote_port', 'PORT'),
                            ('local_destination', 'DEST'), ('message', 'STATE')])
    else:
        print("no tunnels configured")
    return EXIT_OK


def _tunnels_start_stop(args, start):
    if not getattr(args, 'all', False) and not args.name:
        print("error: provide a tunnel name or --all", file=sys.stderr)
        return EXIT_USAGE
    ctrl, cm, tm = _build_context(args, need_tunnels=True)
    targets = []
    if getattr(args, 'all', False):
        targets = [t for t in cm.get_tunnels()
                   if t.get('client_device_id') == ctrl.get_my_device_id()]
        if not targets:
            print("no tunnels assigned to this device")
            return EXIT_OK
    else:
        tunnel, err = _resolve_tunnel(cm, args.name)
        if err:
            print(f"error: {err}", file=sys.stderr)
            return EXIT_USAGE
        targets = [tunnel]

    failures = 0
    for t in targets:
        if start:
            ok, msg = tm.start_tunnel(t['id'])
            print(f"{t.get('hostname')}: {'started' if ok else 'failed'} — {msg}")
            if not ok:
                failures += 1
        else:
            tm.stop_tunnel(t['id'])
            print(f"{t.get('hostname')}: stopped")
    return EXIT_PARTIAL if failures else EXIT_OK


def cmd_tunnels_start(args):
    return _tunnels_start_stop(args, start=True)


def cmd_tunnels_stop(args):
    return _tunnels_start_stop(args, start=False)


def cmd_tunnels_log(args):
    ctrl, cm, tm = _build_context(args, need_tunnels=True)
    tunnel, err = _resolve_tunnel(cm, args.name)
    if err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE
    text = tm.get_tunnel_log(tunnel['id'])
    # frpc emits ANSI colors that cmd renders as literal escapes
    text = re.sub(r'\x1b\[[0-9;]*m', '', text)
    if args.lines:
        text = ''.join(text.splitlines(keepends=True)[-args.lines:])
    print(text or "(no log entries)")
    return EXIT_OK


def cmd_servers_list(args):
    ctrl, cm, _tm = _build_context(args)
    tunnels_by_server = {}
    for t in cm.get_tunnels():
        tunnels_by_server[t.get('server_id')] = tunnels_by_server.get(t.get('server_id'), 0) + 1
    rows = [{
        'id': s['id'], 'name': s.get('name', ''),
        'ip_address': s.get('ip_address', ''),
        'admin_user': s.get('admin_user', ''),
        'transport': s.get('transport', 'auto'),
        'provisioned': bool(s.get('is_provisioned')),
        'tunnels': tunnels_by_server.get(s['id'], 0),
    } for s in cm.get_servers()]
    if args.json:
        print(json.dumps(rows, indent=2))
    elif rows:
        disp = [dict(r, id=r['id'][:8]) for r in rows]
        _print_table(disp, [('id', 'ID'), ('name', 'NAME'),
                            ('ip_address', 'IP / HOST'),
                            ('admin_user', 'ADMIN'), ('transport', 'TRANSPORT'),
                            ('provisioned', 'PROVISIONED'), ('tunnels', 'TUNNELS')])
    else:
        print("no servers configured")
    return EXIT_OK


def _provision(ctrl, cm, server, admin_user, admin_password, certbot_email):
    """Runs ServerProvisioner.provision_vps + route sync. Returns success bool."""
    pub_key = ctrl.get_automation_public_key()
    if not pub_key:
        gen = ctrl.generate_ssh_key_pair()
        if gen:
            ctrl.save_automation_credentials(gen[0], gen[1], gen[2])
            pub_key = ctrl.get_automation_public_key()
    if not pub_key:
        print("error: could not read or generate an automation SSH key.", file=sys.stderr)
        return False
    frp_token = ctrl.get_or_create_frp_token()
    if not frp_token:
        print("error: could not create an FRP auth token.", file=sys.stderr)
        return False

    provisioner = ServerProvisioner(
        host=server['ip_address'], admin_user=admin_user,
        admin_password=admin_password, automation_public_key=pub_key,
        frp_token=frp_token, frp_version=get_frp_version(),
        certbot_email=certbot_email)
    success, logs = provisioner.provision_vps()
    for line in logs:
        print(line)
    if success:
        server['is_provisioned'] = True
        server['admin_user'] = admin_user
        server['certbot_email'] = certbot_email
        cm.update_object(server['id'], server)
        print(f"server '{server.get('name')}' provisioned.")
    else:
        print(f"provisioning FAILED for '{server.get('name')}'.", file=sys.stderr)
    return success


def _resolve_provision_inputs(server, args):
    """(user, password, email) — args → server object → env/prompt."""
    admin_user = getattr(args, 'user', None) or server.get('admin_user') or 'root'
    certbot_email = getattr(args, 'email', None) or server.get('certbot_email') or ''
    password = (getattr(args, 'admin_pass', None)
                or os.environ.get('NN_ADMIN_PASS'))
    if password is None and sys.stdin.isatty():
        password = getpass.getpass(
            f"SSH/sudo password for {admin_user}@{server['ip_address']}: ")
    if password is None:
        return None, None, None
    return admin_user, password, certbot_email


def cmd_servers_provision(args):
    ctrl, cm, _tm = _build_context(args)
    server, err = _resolve_server(cm, args.name)
    if err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE
    admin_user, password, email = _resolve_provision_inputs(server, args)
    if admin_user is None:
        print("error: admin password required — pass --admin-pass, set "
              "NN_ADMIN_PASS, or use an interactive shell.", file=sys.stderr)
        return EXIT_LOCKED
    ok = _provision(ctrl, cm, server, admin_user, password, email)
    if ok:
        _sync_routes(ctrl, cm, server)
    return EXIT_OK if ok else EXIT_FAIL


def _sync_routes(ctrl, cm, server):
    """Headless route sync — key auth only, no password prompt."""
    creds = ctrl.get_automation_credentials() or {}
    key_path = creds.get('ssh_private_key_path')
    key_ok = bool(key_path) and os.path.exists(key_path)
    if not key_ok or not server.get('admin_user'):
        print(f"route sync for '{server.get('name')}' skipped: automation key "
              "or admin_user unavailable (provision first).", file=sys.stderr)
        return False
    tunnels = [t for t in cm.get_tunnels() if t.get('server_id') == server['id']]
    provisioner = ServerProvisioner(
        host=server['ip_address'], admin_user=server['admin_user'],
        admin_key_path=key_path,
        admin_key_passphrase=creds.get('ssh_private_key_passphrase'),
        frp_version=get_frp_version(),
        certbot_email=server.get('certbot_email', ''))
    success, logs = provisioner.sync_server_routes(tunnels)
    for line in logs:
        print(line)
    if success:
        server['foreign_routes'] = provisioner.discovered_routes
        cm.update_object(server['id'], server)
    return success


def cmd_servers_sync(args):
    ctrl, cm, _tm = _build_context(args)
    server, err = _resolve_server(cm, args.name)
    if err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE
    return EXIT_OK if _sync_routes(ctrl, cm, server) else EXIT_FAIL


def cmd_apply(args):
    ctrl, cm, tm = _build_context(args, need_tunnels=True)
    try:
        doc = configfile.load_config(args.file)
        ops, desired_servers, desired_tunnels = configfile.plan(
            cm, doc, ctrl.get_my_device_id())
        if args.prune:
            ops += configfile.prune_ops(cm, doc)
    except configfile.ConfigFileError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_USAGE

    if args.dry_run or args.json:
        listing = [{'action': a, 'type': k, 'name': n}
                   for a, k, n, _p in ops]
        if args.json:
            print(json.dumps({'dry_run': args.dry_run, 'ops': listing}, indent=2))
        else:
            for o in listing:
                print(f"  {o['action']:9} {o['type']:7} {o['name']}")
    if args.dry_run:
        return EXIT_OK

    summary = configfile.execute(cm, ops, desired_servers, desired_tunnels,
                                 ctrl.get_my_device_id())

    # start/stop tunnels assigned to this device
    failed_starts = 0
    for tid in summary['start']:
        t = cm.get_object_by_id(tid)
        if t and t.get('client_device_id') == ctrl.get_my_device_id():
            ok, msg = tm.start_tunnel(tid)
            if not ok:
                failed_starts += 1
                print(f"  start {t.get('hostname')}: {msg}", file=sys.stderr)
    for tid in summary['stop']:
        tm.stop_tunnel(tid)

    # provisioning opt-ins
    provision_fail = 0
    for s in desired_servers:
        if s.pop('provision', False):
            obj = cm.get_object_by_id(s.get('_id')) if s.get('_id') else None
            if obj:
                admin_user, password, email = _resolve_provision_inputs(obj, args)
                if admin_user is None:
                    print(f"  provision {s['name']}: skipped — no admin password",
                          file=sys.stderr)
                    provision_fail += 1
                elif not _provision(ctrl, cm, obj, admin_user, password, email):
                    provision_fail += 1

    # nginx route sync for servers whose tunnels changed — payloads carry
    # server_id even for deletes (post-delete store lookups return None)
    sync_fail = 0
    if not args.skip_routes:
        touched = {p.get('server_id') for a, k, _n, p in ops
                   if k == 'tunnel' and a in ('add', 'update', 'delete')
                   and p.get('server_id')}
        for sid in touched:
            server = cm.get_object_by_id(sid)
            if server and not _sync_routes(ctrl, cm, server):
                sync_fail += 1

    for kind, name in summary['added']:
        print(f"  added     {kind} {name}")
    for kind, name in summary['updated']:
        print(f"  updated   {kind} {name}")
    for kind, name in summary['deleted']:
        print(f"  deleted   {kind} {name}")
    unchanged = sum(1 for a, _k, _n, _p in ops if a == 'unchanged')
    if unchanged:
        print(f"  unchanged ×{unchanged}")
    print("apply complete" + ("" if not (failed_starts or provision_fail or sync_fail)
                              else " (with failures)"))
    return EXIT_PARTIAL if (failed_starts or provision_fail or sync_fail) else EXIT_OK


def cmd_export(args):
    _ctrl, cm, _tm = _build_context(args)
    if not os.path.exists(cm.check_file):
        print("error: store not initialized — nothing to export.", file=sys.stderr)
        return EXIT_FAIL
    src_dir = get_app_data_dir()
    try:
        with zipfile.ZipFile(args.dest, 'w', zipfile.ZIP_DEFLATED) as z:
            for sub in ('SyncData', 'ssh_keys'):
                sub_dir = os.path.join(src_dir, sub)
                if not os.path.isdir(sub_dir):
                    continue
                for root, _dirs, files in os.walk(sub_dir):
                    for name in files:
                        p = os.path.join(root, name)
                        z.write(p, os.path.relpath(p, src_dir))
    except OSError as e:
        print(f"error: export failed: {e}", file=sys.stderr)
        return EXIT_FAIL
    print(f"backup exported: {args.dest}")
    return EXIT_OK


def cmd_auth_login(args):
    ctrl = CliController()
    cm = ConfigManager(ctrl)
    ctrl.config_manager = cm
    password = os.environ.get(nn_secrets.ENV_PASSWORD)
    if not password:
        if not sys.stdin.isatty():
            print("error: no TTY — set NN_PASSWORD or use an interactive shell.",
                  file=sys.stderr)
            return EXIT_LOCKED
        password = getpass.getpass("Master password: ")
    ok, recovery_key = cm.unlock_with_password(password)
    if not ok:
        print("error: wrong master password — not stored." + _env_quote_hint(),
              file=sys.stderr)
        return EXIT_LOCKED
    ok, msg = nn_secrets.set_in_keyring(password)
    print(msg)
    if recovery_key:
        print(f"New store initialized. Recovery key (keep it safe): {recovery_key}")
    return EXIT_OK if ok else EXIT_FAIL


def cmd_auth_logout(args):
    ok, msg = nn_secrets.delete_from_keyring()
    print(msg)
    return EXIT_OK if ok else EXIT_FAIL


def cmd_auth_status(args):
    src = "none"
    if os.environ.get(nn_secrets.ENV_PASSWORD):
        src = f"env ({nn_secrets.ENV_PASSWORD})"
    elif nn_secrets.get_from_keyring():
        src = "os keychain"
    out = {'source': src,
           'interactive_fallback': sys.stdin.isatty()}
    if getattr(args, 'json', False):
        print(json.dumps(out, indent=2))
    else:
        print(f"password source: {src}"
              + (" (interactive prompt available)" if out['interactive_fallback']
                 and src == 'none' else ""))
    return EXIT_OK


def cmd_version(args):
    print(f"nn {get_version()} (frp {get_frp_version()})")
    return EXIT_OK


# ------------------------------------------------------------------
# Entry
# ------------------------------------------------------------------

def _add_tunnel_verbs(subparsers, shorthand=False):
    """Registers list/start/stop/log. With shorthand=True these sit at the
    top level (`nn start` ≡ `nn tunnels start`)."""
    help_of = (f"shorthand for 'tunnels {{}}'".format if shorthand
               else lambda _: None)
    tl = subparsers.add_parser('list', help=help_of('list'))
    tl.add_argument('--json', action='store_true')
    tl.set_defaults(func=cmd_tunnels_list)
    for verb, fn in (('start', cmd_tunnels_start), ('stop', cmd_tunnels_stop)):
        sp = subparsers.add_parser(verb, help=help_of(verb))
        sp.add_argument('name', nargs='?', help="tunnel hostname or id prefix")
        sp.add_argument('--all', action='store_true',
                        help=f"{verb} every tunnel assigned to this device")
        sp.set_defaults(func=fn)
    lg = subparsers.add_parser('log', help=help_of('log'))
    lg.add_argument('name', help="tunnel hostname or id prefix")
    lg.add_argument('--lines', type=int, default=0, metavar='N')
    lg.set_defaults(func=cmd_tunnels_log)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog='nn', description="NerazimNet command-line interface.")
    p.add_argument('--config-dir', metavar='DIR',
                   help="override the app-data directory ($NN_CONFIG_DIR)")
    p.add_argument('-v', '--verbose', action='store_true',
                   help="DEBUG logging on stderr (file log is always full)")
    p.add_argument('-q', '--quiet', action='store_true',
                   help="errors only on stderr (command output unaffected)")
    p.add_argument('-V', '--version', action='version',
                   version=f"nn {get_version()} (frp {get_frp_version()})")
    sub = p.add_subparsers(dest='command', required=True)

    s = sub.add_parser('status', help="daemon + tunnel rollup")
    s.add_argument('--json', action='store_true')
    s.set_defaults(func=cmd_status)

    t = sub.add_parser('tunnels', help="tunnel operations")
    ts = t.add_subparsers(dest='action', required=True)
    _add_tunnel_verbs(ts)
    _add_tunnel_verbs(sub, shorthand=True)

    sv = sub.add_parser('servers', help="server operations")
    svs = sv.add_subparsers(dest='action', required=True)
    sl = svs.add_parser('list')
    sl.add_argument('--json', action='store_true')
    sl.set_defaults(func=cmd_servers_list)
    sp = svs.add_parser('provision', help="install frps/nginx/firewall on a VPS")
    sp.add_argument('name', help="server name or id prefix")
    sp.add_argument('--user', help="admin/sudo user (default: stored or 'root')")
    sp.add_argument('--email', help="certbot email")
    sp.add_argument('--admin-pass', help="admin password (or $NN_ADMIN_PASS)")
    sp.set_defaults(func=cmd_servers_provision)
    ss = svs.add_parser('sync', help="push tunnel routes to a server's nginx")
    ss.add_argument('name', help="server name or id prefix")
    ss.set_defaults(func=cmd_servers_sync)

    a = sub.add_parser('apply', help="apply a declarative nerazimnet.toml")
    a.add_argument('file')
    a.add_argument('--prune', action='store_true',
                   help="delete store objects absent from the file")
    a.add_argument('--dry-run', action='store_true',
                   help="print the change set without writing")
    a.add_argument('--skip-routes', action='store_true',
                   help="don't push nginx route sync after tunnel changes")
    a.add_argument('--user', help="admin user for provision = true servers")
    a.add_argument('--email', help="certbot email for provisioning")
    a.add_argument('--admin-pass', help="admin password (or $NN_ADMIN_PASS)")
    a.add_argument('--json', action='store_true')
    a.set_defaults(func=cmd_apply)

    e = sub.add_parser('export', help="write an encrypted backup zip")
    e.add_argument('dest', help="output .zip path")
    e.set_defaults(func=cmd_export)

    au = sub.add_parser('auth', help="keychain credential management")
    aus = au.add_subparsers(dest='action', required=True)
    aus.add_parser('login', help="verify password and store in OS keychain"
                   ).set_defaults(func=cmd_auth_login)
    aus.add_parser('logout', help="remove the stored keychain entry"
                   ).set_defaults(func=cmd_auth_logout)
    ast = aus.add_parser('status', help="show which password source resolves")
    ast.add_argument('--json', action='store_true')
    ast.set_defaults(func=cmd_auth_status)

    v = sub.add_parser('version', help="print versions")
    v.set_defaults(func=cmd_version)
    return p


def _normalize_help(argv):
    """git-style `help` in command position → `-h`:
    `nn help [cmd [sub]]` and `nn <group> help [sub]`."""
    argv = list(argv)
    i = 0  # skip leading global flags to find the command word
    while i < len(argv):
        a = argv[i]
        if a == '--config-dir':
            i += 2
        elif a.startswith('--config-dir=') or a in ('-v', '--verbose',
                                                    '-q', '--quiet'):
            i += 1
        else:
            break
    if i < len(argv) and argv[i] == 'help':
        return argv[:i] + argv[i + 1:] + ['-h']
    if (i + 1 < len(argv) and argv[i] in ('tunnels', 'servers', 'auth')
            and argv[i + 1] == 'help'):
        return argv[:i + 1] + argv[i + 2:] + ['-h']
    return argv


def main(argv=None):
    parser = build_parser()
    argv = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(_normalize_help(argv))
    if args.config_dir:
        os.environ['NN_CONFIG_DIR'] = args.config_dir
    # Console handler verbosity — the file log always stays full DEBUG.
    level = (logging.DEBUG if args.verbose
             else logging.ERROR if args.quiet else logging.WARNING)
    setup_logger(console_level=level)
    for h in logging.getLogger().handlers:
        if (isinstance(h, logging.StreamHandler)
                and not isinstance(h, logging.FileHandler)):
            h.setLevel(level)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("aborted.", file=sys.stderr)
        return EXIT_FAIL


if __name__ == '__main__':
    sys.exit(main())
