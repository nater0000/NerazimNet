"""Declarative config-file support (`nn apply`).

Schema v1 mirrors the ConfigManager object fields — see
docs/cli-and-config-deploys.md §3. Strings may reference environment
variables as `${VAR}` so secrets never live in the file.
"""
import ipaddress
import logging
import os
import re

import toml

SCHEMA_VERSION = 1

_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.\-]*")
_WILDCARD_RE = re.compile(r"\*\.[A-Za-z0-9][A-Za-z0-9.\-]*")
_EXTRA_PORT_RE = re.compile(r"(?:(?:raw|tcp|udp|http|wss):)?\d+(?:-\d+)?:[\w.\-]+:\d+(?:-\d+)?")
_RATE_LIMIT_RE = re.compile(r"\d+r/[sm]")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_AUTH_USER_RE = re.compile(r"[a-zA-Z0-9_.\-]+")
_LOCAL_DEST_RE = re.compile(r"^[^\s:]+:\d{1,5}$")
_TRANSPORTS = ("auto", "quic", "tcp", "websocket")
_ROUTE_TYPES = ("tunnel", "wildcard", "local")
_UPLOAD_SIZES = ("", "10m", "100m", "1g", "0")


class ConfigFileError(Exception):
    """Validation or interpolation failure — message is user-facing."""


# ------------------------------------------------------------------
# Loading / interpolation
# ------------------------------------------------------------------

def _interpolate(value):
    """Expands ${VAR} env references in strings; recurses containers."""
    if isinstance(value, str):
        def rep(m):
            env = os.environ.get(m.group(1))
            if env is None:
                raise ConfigFileError(f"environment variable ${{{m.group(1)}}} is not set")
            return env
        return _ENV_RE.sub(rep, value)
    if isinstance(value, list):
        return [_interpolate(v) for v in value]
    if isinstance(value, dict):
        return {k: _interpolate(v) for k, v in value.items()}
    return value


def load_config(path: str) -> dict:
    """Loads and interpolates a nerazimnet.toml. Raises ConfigFileError."""
    try:
        with open(path, 'r', encoding='utf-8') as f:
            doc = toml.load(f)
    except FileNotFoundError:
        raise ConfigFileError(f"config file not found: {path}")
    except toml.TomlDecodeError as e:
        raise ConfigFileError(f"TOML parse error in {path}: {e}")

    version = doc.get('version', 1)
    if version != SCHEMA_VERSION:
        raise ConfigFileError(
            f"unsupported schema version {version} (this build understands {SCHEMA_VERSION})")
    for key in doc:
        if key not in ('version', 'server', 'tunnel'):
            raise ConfigFileError(f"unknown top-level key '{key}'")
    doc['server'] = _interpolate(doc.get('server') or [])
    doc['tunnel'] = _interpolate(doc.get('tunnel') or [])
    if not isinstance(doc['server'], list) or not isinstance(doc['tunnel'], list):
        raise ConfigFileError("server/tunnel must be arrays of tables ([[server]] / [[tunnel]])")
    return doc


# ------------------------------------------------------------------
# Normalization + validation (mirrors ServerDialog / TunnelDialog rules)
# ------------------------------------------------------------------

def _s(value) -> str:
    return str(value).strip() if value is not None else ""


def norm_server(entry: dict, index: int) -> dict:
    """File [[server]] → store object fields. Raises ConfigFileError."""
    label = entry.get('name') or f"server[{index}]"
    name = _s(entry.get('name'))
    ip_address = _s(entry.get('ip_address') or entry.get('ip'))
    admin_user = _s(entry.get('admin_user'))
    email = _s(entry.get('certbot_email'))
    transport = _s(entry.get('transport') or 'auto').lower()

    if not name:
        raise ConfigFileError(f"server[{index}]: 'name' is required")
    if not ip_address:
        raise ConfigFileError(f"server '{name}': 'ip_address' is required")
    if not admin_user:
        raise ConfigFileError(
            f"server '{name}': 'admin_user' is required (sudo-capable user for provisioning/route sync)")
    if email and not _EMAIL_RE.fullmatch(email):
        raise ConfigFileError(f"server '{name}': certbot_email '{email}' looks invalid")
    if transport not in _TRANSPORTS:
        raise ConfigFileError(
            f"server '{name}': transport must be one of {_TRANSPORTS}, got '{transport}'")

    return {
        'name': name,
        'ip_address': ip_address,
        'admin_user': admin_user,
        'certbot_email': email,
        'transport': transport,
        'is_provisioned': bool(entry.get('is_provisioned', False)),
        'provision': bool(entry.get('provision', False)),  # apply-time flag, not stored
        'obj_type': 'server',
    }


def _resolve_server_ref(ref: str, servers_by_name: dict, servers_by_id: dict) -> str:
    sid = servers_by_name.get(ref)
    if sid:
        return sid
    if ref in servers_by_id:
        return ref
    raise ConfigFileError(
        f"server '{ref}' not found — declare a [[server]] with that name "
        f"or reference an existing server id")


def _resolve_client_ref(ref, my_device_id: str, clients_by_name: dict) -> str:
    """'this'|'self' → local device id; else client name or raw device id."""
    if ref is None or _s(ref).lower() in ('this', 'self', ''):
        if not my_device_id:
            raise ConfigFileError(
                "client defaults to this device, but no local device id is available "
                "(is Syncthing configured?)")
        return my_device_id
    sref = _s(ref)
    if sref in clients_by_name:
        return clients_by_name[sref]
    return sref  # raw device id


def _next_remote_port(server_id: str, existing_tunnels: list, claimed: set) -> str:
    """Same allocation rule as TunnelDialog._default_remote_port."""
    used = set()
    for t in existing_tunnels:
        if server_id and t.get('server_id') != server_id:
            continue
        try:
            used.add(int(t.get('remote_port') or 0))
        except (TypeError, ValueError):
            pass
        for spec in (t.get('extra_ports') or '').split(','):
            m = re.fullmatch(r'\s*(?:(?:raw|tcp|udp|http|wss):)?(\d+)(?:-(\d+))?:.*', spec.strip())
            if m:
                used.add(int(m.group(2) or m.group(1)))
    port = max(used, default=9999) + 1
    while port in claimed:
        port += 1
    claimed.add(port)
    return str(port)


def norm_tunnel(entry: dict, index: int, servers_by_name: dict, servers_by_id: dict,
                my_device_id: str, clients_by_name: dict, existing_tunnels: list,
                claimed_ports: set) -> dict:
    """File [[tunnel]] → store object fields + apply-time 'started' flag."""
    route_type = _s(entry.get('route_type') or 'tunnel').lower()
    hostname = _s(entry.get('hostname') or entry.get('name'))

    if route_type not in _ROUTE_TYPES:
        raise ConfigFileError(
            f"tunnel '{hostname or index}': route_type must be one of {_ROUTE_TYPES}")
    if not hostname:
        raise ConfigFileError(f"tunnel[{index}]: 'hostname' is required")
    if route_type == 'wildcard' and not hostname.startswith('*.'):
        raise ConfigFileError(
            f"tunnel '{hostname}': wildcard routes need a hostname like '*.lab.example.com'")
    if route_type != 'wildcard' and hostname.startswith('*.'):
        raise ConfigFileError(
            f"tunnel '{hostname}': a '*.hostname' requires route_type = 'wildcard'")
    pattern = _WILDCARD_RE if route_type == 'wildcard' else _HOST_RE
    if not pattern.fullmatch(hostname):
        raise ConfigFileError(f"tunnel '{hostname}': invalid hostname characters")

    server_ref = entry.get('server')
    if not server_ref:
        raise ConfigFileError(f"tunnel '{hostname}': 'server' is required (name or id)")
    server_id = _resolve_server_ref(_s(server_ref), servers_by_name, servers_by_id)

    remote_port = entry.get('remote_port')
    auto_port = remote_port is None or _s(remote_port) == ''
    if auto_port:
        remote_port = _next_remote_port(server_id, existing_tunnels, claimed_ports)
    else:
        try:
            port_n = int(remote_port)
            if not 1 <= port_n <= 65535:
                raise ValueError
        except (TypeError, ValueError):
            raise ConfigFileError(
                f"tunnel '{hostname}': remote_port must be 1-65535, got '{remote_port}'")
        remote_port = str(port_n)

    extra_ports = entry.get('extra_ports') or ''
    if isinstance(extra_ports, list):
        extra_ports = ','.join(_s(s) for s in extra_ports)
    extra_ports = _s(extra_ports)
    for spec in (p.strip() for p in extra_ports.split(',') if p.strip()):
        if not _EXTRA_PORT_RE.fullmatch(spec):
            raise ConfigFileError(
                f"tunnel '{hostname}': invalid extra port spec '{spec}' "
                "(format: [raw:|tcp:|udp:|http:|wss:]port:host:port)")

    allowed_ips = entry.get('allowed_ips') or ''
    if isinstance(allowed_ips, list):
        allowed_ips = ', '.join(_s(s) for s in allowed_ips)
    allowed_ips = _s(allowed_ips)
    for tok in (t.strip() for t in allowed_ips.split(',') if t.strip()):
        try:
            ipaddress.ip_network(tok, strict=False)
        except ValueError:
            raise ConfigFileError(
                f"tunnel '{hostname}': invalid IP/CIDR in allowed_ips: '{tok}'")

    rate_limit = _s(entry.get('rate_limit')).lower()
    if rate_limit:
        if rate_limit.isdigit():
            rate_limit = f"{rate_limit}r/s"
        if not _RATE_LIMIT_RE.fullmatch(rate_limit) or int(rate_limit[:-3]) < 1:
            raise ConfigFileError(
                f"tunnel '{hostname}': invalid rate_limit '{rate_limit}' "
                "(e.g. '10r/s', '100r/m', or a bare number of req/sec)")

    proxy_timeout = _s(entry.get('proxy_timeout'))
    if proxy_timeout:
        if not proxy_timeout.isdigit() or not 1 <= int(proxy_timeout) <= 86400:
            raise ConfigFileError(
                f"tunnel '{hostname}': proxy_timeout must be seconds 1-86400")

    max_upload = _s(entry.get('max_upload_size')).lower()
    if max_upload and max_upload not in _UPLOAD_SIZES:
        raise ConfigFileError(
            f"tunnel '{hostname}': max_upload_size must be one of {_UPLOAD_SIZES[1:]}")

    auth_user = _s(entry.get('auth_user'))
    auth_password = str(entry.get('auth_password') or '')
    if bool(auth_user) != bool(auth_password):
        raise ConfigFileError(
            f"tunnel '{hostname}': basic auth needs both auth_user and auth_password (or neither)")
    if auth_user and not _AUTH_USER_RE.fullmatch(auth_user):
        raise ConfigFileError(
            f"tunnel '{hostname}': auth_user may only contain letters, digits, '_', '.', '-'")

    local_dest = _s(entry.get('local_destination') or entry.get('local'))
    if route_type == 'local':
        local_dest = ''
    elif not _LOCAL_DEST_RE.match(local_dest):
        raise ConfigFileError(
            f"tunnel '{hostname}': local_destination must be 'host:port', got '{local_dest or '<empty>'}'")

    client_device_id = _resolve_client_ref(
        entry.get('client'), my_device_id, clients_by_name)

    return {
        'hostname': hostname,
        'server_id': server_id,
        'remote_port': remote_port,
        'local_destination': local_dest,
        'client_device_id': client_device_id,
        'extra_ports': extra_ports,
        'allowed_ips': allowed_ips,
        'rate_limit': rate_limit,
        'max_upload_size': max_upload,
        'proxy_timeout': proxy_timeout,
        'auth_user': auth_user,
        'auth_password': auth_password,
        'route_type': route_type,
        'obj_type': 'tunnel',
        'started': bool(entry.get('started', False)),  # apply-time flag
        '_auto_port': auto_port,  # file omitted remote_port → keep existing on update
    }


# ------------------------------------------------------------------
# Diff / apply
# ------------------------------------------------------------------

_STORED_TUNNEL_FIELDS = (
    'hostname', 'server_id', 'remote_port', 'local_destination',
    'client_device_id', 'extra_ports', 'allowed_ips', 'rate_limit',
    'max_upload_size', 'proxy_timeout', 'auth_user', 'auth_password',
    'route_type',
)
_STORED_SERVER_FIELDS = (
    'name', 'ip_address', 'admin_user', 'certbot_email', 'transport',
    'is_provisioned',
)


def _merge(existing: dict, desired: dict, fields: tuple) -> dict | None:
    """Overlays desired fields onto an existing store object. Returns the
    merged object, or None when nothing changed. Adding an absent field
    whose desired value is empty doesn't count as a change."""
    merged = dict(existing)
    for f in fields:
        v = desired.get(f)
        if v is not None:
            merged[f] = v
    for f in fields:
        if f not in existing and desired.get(f) in ('', [], None, False):
            merged.pop(f, None)
    return merged if merged != existing else None


def plan(cm, doc: dict, my_device_id: str) -> tuple[list, list, list]:
    """Builds the op list. Returns (ops, desired_servers, desired_tunnels)
    where ops are tuples ('add'|'update'|'unchanged'|'delete', kind, name, payload).
    Deletes are only produced when called via plan_with_prune."""
    servers_by_name = {s.get('name'): s['id'] for s in cm.get_servers() if s.get('name')}
    servers_by_id = {s['id']: s for s in cm.get_servers()}
    clients_by_name = {c.get('name'): c.get('syncthing_id')
                       for c in cm.get_clients() if c.get('name') and c.get('syncthing_id')}

    desired_servers = [norm_server(e, i) for i, e in enumerate(doc['server'])]
    names = [s['name'] for s in desired_servers]
    if len(names) != len(set(names)):
        raise ConfigFileError("duplicate server name in config file")
    # File-declared servers must also resolve server refs in tunnels
    for s in desired_servers:
        servers_by_name.setdefault(s['name'], f"file:{s['name']}")

    existing_tunnels = cm.get_tunnels()
    claimed = set()
    desired_tunnels = []
    for i, e in enumerate(doc['tunnel']):
        desired_tunnels.append(
            norm_tunnel(e, i, servers_by_name, servers_by_id, my_device_id,
                        clients_by_name, existing_tunnels, claimed))
    hostnames = [t['hostname'] for t in desired_tunnels]
    if len(hostnames) != len(set(hostnames)):
        raise ConfigFileError("duplicate tunnel hostname in config file")

    ops = []
    existing_servers = {s.get('name'): s for s in cm.get_servers() if s.get('name')}
    for s in desired_servers:
        ex = existing_servers.get(s['name'])
        if ex is None:
            ops.append(('add', 'server', s['name'], s))
        else:
            merged = _merge(ex, s, _STORED_SERVER_FIELDS)
            ops.append(('update' if merged else 'unchanged', 'server', s['name'],
                        merged or ex))
            s['_id'] = ex['id']  # for tunnel server refs resolved later

    existing_tunnels_by_host = {t.get('hostname'): t
                                for t in existing_tunnels if t.get('hostname')}
    for t in desired_tunnels:
        ex = existing_tunnels_by_host.get(t['hostname'])
        if ex is None:
            ops.append(('add', 'tunnel', t['hostname'], t))
        else:
            if t.pop('_auto_port', False) and ex.get('remote_port'):
                t['remote_port'] = ex['remote_port']
            merged = _merge(ex, t, _STORED_TUNNEL_FIELDS)
            # auto_start_on_device_ids: 'started' controls ONLY this
            # device's membership; other devices' entries are preserved.
            auto = set(ex.get('auto_start_on_device_ids') or [])
            if t['started']:
                auto.add(my_device_id)
            else:
                auto.discard(my_device_id)
            auto_sorted = sorted(auto)
            if ex.get('auto_start_on_device_ids', []) != auto_sorted:
                if merged is None:
                    merged = dict(ex)
                merged['auto_start_on_device_ids'] = auto_sorted
            t['_id'] = ex['id']
            ops.append(('update' if merged else 'unchanged', 'tunnel',
                        t['hostname'], merged or ex))
    return ops, desired_servers, desired_tunnels


def prune_ops(cm, doc: dict) -> list:
    """Deletes for objects absent from the file. Pruning is gated per
    type: servers are only pruned when the file declares a [[server]]
    section, tunnels likewise — a file describing only tunnels never
    deletes servers."""
    ops = []
    if 'server' in doc:
        names = {_s(s.get('name')) for s in doc['server']}
        for s in cm.get_servers():
            if s.get('name') not in names:
                ops.append(('delete', 'server', s.get('name') or s['id'], s))
    if 'tunnel' in doc:
        hosts = {_s(t.get('hostname') or t.get('name')) for t in doc['tunnel']}
        for t in cm.get_tunnels():
            if t.get('hostname') not in hosts:
                ops.append(('delete', 'tunnel', t.get('hostname') or t['id'], t))
    return ops


def execute(cm, ops: list, desired_servers: list, desired_tunnels: list,
            my_device_id: str) -> dict:
    """Applies ops to the store. Returns a summary:
        {'added': [], 'updated': [], 'deleted': [], 'start': [], 'stop': []}
    'start'/'stop' hold tunnel ids the caller should start/stop via
    TunnelManager. Server adds are written before tunnels so file-declared
    server references resolve to real ids."""
    summary = {'added': [], 'updated': [], 'deleted': [],
               'start': [], 'stop': []}
    file_server_ids = {}  # "file:name" -> real id after add

    def strip(obj):
        o = dict(obj)
        o.pop('started', None)
        o.pop('provision', None)
        o.pop('_id', None)
        o.pop('_auto_port', None)
        return o

    # servers first — tunnel server_id refs may point at file-declared
    # ones; deletes are deferred until after tunnels are removed so a
    # server is never deleted while its tunnels still exist
    deferred_deletes = []
    for action, kind, name, payload in ops:
        if kind != 'server':
            continue
        if action == 'add':
            new_id = cm.add_object('server', strip(payload))
            file_server_ids[f"file:{name}"] = new_id
            payload['_id'] = new_id
            summary['added'].append(('server', name))
        elif action == 'update':
            cm.update_object(payload['id'], strip(payload))
            summary['updated'].append(('server', name))
        elif action == 'delete':
            deferred_deletes.append((name, payload))

    started_by_id = {}
    for t in desired_tunnels:
        sid = t.get('server_id')
        if sid in file_server_ids:
            t['server_id'] = file_server_ids[sid]
        if t.get('_id'):
            started_by_id[t['_id']] = t.get('started', False)

    for action, kind, name, payload in ops:
        if kind != 'tunnel':
            continue
        if action == 'add':
            obj = strip(payload)
            started = payload.get('started', False)
            obj['auto_start_on_device_ids'] = [my_device_id] if started and my_device_id else []
            new_id = cm.add_object('tunnel', obj)
            payload['_id'] = new_id
            summary['added'].append(('tunnel', name))
            if started:
                summary['start'].append(new_id)
        elif action == 'update':
            cm.update_object(payload['id'], strip(payload))
            summary['updated'].append(('tunnel', name))
            auto = payload.get('auto_start_on_device_ids') or []
            (summary['start'] if my_device_id in auto else summary['stop']).append(payload['id'])
        elif action == 'unchanged':
            auto = payload.get('auto_start_on_device_ids') or []
            if started_by_id.get(payload['id']) and my_device_id in auto:
                summary['start'].append(payload['id'])
        elif action == 'delete':
            summary['stop'].append(payload['id'])
            summary['deleted'].append(('tunnel', name))
            cm.delete_object(payload['id'])

    for name, payload in deferred_deletes:
        cm.delete_object(payload['id'])
        summary['deleted'].append(('server', name))
    return summary
