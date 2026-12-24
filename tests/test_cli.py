"""Tests for the nn CLI surface (src/cli.py) and secrets resolution."""
import json
import os
import sys
import zipfile

import pytest

import cli
from cli import CliController
from utils import secrets as nn_secrets
from controllers.config_manager import ConfigManager


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------

@pytest.fixture
def appdata(tmp_path, monkeypatch):
    """Isolated app-data dir everywhere the code resolves it."""
    monkeypatch.setattr(
        'controllers.config_manager.get_app_data_dir', lambda: str(tmp_path))
    monkeypatch.setattr(
        'utils.crypto.get_app_data_dir', lambda: str(tmp_path))
    monkeypatch.setattr(
        'controllers.tunnel_manager.get_app_data_dir', lambda: str(tmp_path))
    monkeypatch.setattr(cli, 'get_app_data_dir', lambda: str(tmp_path))
    monkeypatch.setattr(cli, 'setup_logger', lambda **kw: None)
    cfg_dir = tmp_path / 'syncthing_config'
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / 'config.xml').write_text(
        '<configuration><device id="self" name="TESTBOX"></device>'
        '</configuration>')
    return tmp_path


@pytest.fixture
def unlocked(appdata, monkeypatch):
    """Initialized store; password resolution stubbed to 'test-pw'."""
    monkeypatch.setattr(
        nn_secrets, 'resolve_password', lambda **kw: 'test-pw')
    monkeypatch.setenv(nn_secrets.ENV_PASSWORD, 'test-pw')
    args = cli.build_parser().parse_args(['status'])
    ctrl, cm, _tm = cli._build_context(args)
    return ctrl, cm


# ------------------------------------------------------------------
# Parser surface
# ------------------------------------------------------------------

@pytest.mark.parametrize('argv', [
    ['status'], ['status', '--json'],
    ['tunnels', 'list'], ['tunnels', 'start', 'app.example.com'],
    ['tunnels', 'stop', '--all'], ['tunnels', 'log', 'x', '--lines', '50'],
    ['servers', 'list'], ['servers', 'provision', 'vps', '--admin-pass', 'p'],
    ['servers', 'sync', 'vps'],
    ['apply', 'f.toml', '--prune', '--dry-run'],
    ['export', 'out.zip'],
    ['auth', 'login'], ['auth', 'logout'], ['auth', 'status', '--json'],
    ['version'], ['--config-dir', '/tmp/x', 'status'],
])
def test_parser_accepts_surface(argv):
    args = cli.build_parser().parse_args(argv)
    assert args.func is not None


def test_parser_requires_command():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args([])


def test_parser_shorthand_verbs():
    p = cli.build_parser()
    args = p.parse_args(['start', 'app.example.com'])
    assert args.func is cli.cmd_tunnels_start
    assert args.name == 'app.example.com'
    args = p.parse_args(['stop', '--all'])
    assert args.func is cli.cmd_tunnels_stop and args.all
    args = p.parse_args(['list', '--json'])
    assert args.func is cli.cmd_tunnels_list
    args = p.parse_args(['log', 'x', '--lines', '5'])
    assert args.func is cli.cmd_tunnels_log and args.lines == 5


@pytest.mark.parametrize('argv,expected', [
    (['help'], ['-h']),
    (['help', 'tunnels'], ['tunnels', '-h']),
    (['help', 'tunnels', 'start'], ['tunnels', 'start', '-h']),
    (['tunnels', 'help'], ['tunnels', '-h']),
    (['tunnels', 'help', 'log'], ['tunnels', 'log', '-h']),
    (['servers', 'help'], ['servers', '-h']),
    (['-q', 'tunnels', 'help'], ['-q', 'tunnels', '-h']),
    (['--config-dir', '/x', 'help', 'status'],
     ['--config-dir', '/x', 'status', '-h']),
    (['status', 'help'], ['status', 'help']),   # not in command position
    (['apply', 'help'], ['apply', 'help']),     # 'help' stays a file arg
])
def test_normalize_help(argv, expected):
    assert cli._normalize_help(argv) == expected


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as e:
        cli.build_parser().parse_args(['-V'])
    assert e.value.code == 0
    assert 'nn ' in capsys.readouterr().out


# ------------------------------------------------------------------
# CliController
# ------------------------------------------------------------------

def test_device_id_parsed_from_config(appdata):
    cfg_dir = appdata / 'syncthing_config'
    (cfg_dir / 'config.xml').write_text(
        '<configuration>'
        '<device id="LOCALDEV-ID"></device>'
        '<folder id="f"><device id="REMOTE-ID"></device></folder>'
        '</configuration>')
    ctrl = CliController()
    assert ctrl.get_my_device_id() == 'LOCALDEV-ID'


def test_device_id_missing_returns_none(appdata):
    (appdata / 'syncthing_config' / 'config.xml').unlink()
    assert CliController().get_my_device_id() is None


def test_controller_no_gui_stubs(appdata):
    ctrl = CliController()
    called = []
    ctrl.after(999, lambda: called.append(1))   # immediate, ignores delay
    assert called == [1]
    ctrl.refresh_dashboard()                    # no-op, no raise
    ctrl.show_notification('t', 'm')            # prints, no raise


# ------------------------------------------------------------------
# Secrets chain
# ------------------------------------------------------------------

def test_env_password_wins(monkeypatch):
    monkeypatch.setenv(nn_secrets.ENV_PASSWORD, 'env-pw')
    monkeypatch.setattr(nn_secrets, 'get_from_keyring', lambda: 'kr-pw')
    assert nn_secrets.resolve_password(prompt=False) == 'env-pw'


def test_keychain_second(monkeypatch):
    monkeypatch.delenv(nn_secrets.ENV_PASSWORD, raising=False)
    monkeypatch.setattr(nn_secrets, 'get_from_keyring', lambda: 'kr-pw')
    assert nn_secrets.resolve_password(prompt=False) == 'kr-pw'


def test_no_source_returns_none_noninteractive(monkeypatch):
    monkeypatch.delenv(nn_secrets.ENV_PASSWORD, raising=False)
    monkeypatch.setattr(nn_secrets, 'get_from_keyring', lambda: None)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    assert nn_secrets.resolve_password() is None


def test_prompt_fallback(monkeypatch):
    monkeypatch.delenv(nn_secrets.ENV_PASSWORD, raising=False)
    monkeypatch.setattr(nn_secrets, 'get_from_keyring', lambda: None)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('getpass.getpass', lambda _p: 'typed-pw')
    assert nn_secrets.resolve_password() == 'typed-pw'


# ------------------------------------------------------------------
# Reference resolution
# ------------------------------------------------------------------

def test_resolve_tunnel_by_hostname_and_prefix(unlocked):
    _ctrl, cm = unlocked
    tid = cm.add_object('tunnel', {'hostname': 'app.example.com',
                                 'client_device_id': 'self'})
    t, err = cli._resolve_tunnel(cm, 'app.example.com')
    assert err is None and t['id'] == tid
    t, err = cli._resolve_tunnel(cm, tid[:8])
    assert err is None and t['id'] == tid


def test_resolve_tunnel_errors(unlocked):
    _ctrl, cm = unlocked
    cm.add_object('tunnel', {'hostname': 'same'})
    cm.add_object('tunnel', {'hostname': 'same2'})
    _t, err = cli._resolve_tunnel(cm, 'nope')
    assert 'no tunnel' in err
    # id-prefix collision → ambiguous (uuid first chars forced same via ids)
    cm._in_memory_state['aa-1'] = {'id': 'aa-1', 'type': 'tunnel', 'hostname': 'h1'}
    cm._in_memory_state['aa-2'] = {'id': 'aa-2', 'type': 'tunnel', 'hostname': 'h2'}
    _t, err = cli._resolve_tunnel(cm, 'aa')
    assert 'ambiguous' in err


def test_resolve_server(unlocked):
    _ctrl, cm = unlocked
    sid = cm.add_object('server', {'name': 'vps', 'ip_address': '1.2.3.4'})
    s, err = cli._resolve_server(cm, 'vps')
    assert err is None and s['id'] == sid
    _s, err = cli._resolve_server(cm, 'missing')
    assert 'no server' in err


# ------------------------------------------------------------------
# Commands
# ------------------------------------------------------------------

def test_locked_store_exit_code(appdata, monkeypatch):
    monkeypatch.setattr(nn_secrets, 'resolve_password', lambda **kw: None)
    monkeypatch.delenv(nn_secrets.ENV_PASSWORD, raising=False)
    args = cli.build_parser().parse_args(['status'])
    with pytest.raises(SystemExit) as e:
        cli._build_context(args)
    assert e.value.code == cli.EXIT_LOCKED


def test_tunnels_list_json(unlocked, capsys):
    _ctrl, cm = unlocked
    cm.add_object('tunnel', {'hostname': 'app.example.com',
                             'remote_port': '31116',
                             'local_destination': '127.0.0.1:3000',
                             'client_device_id': 'self'})
    args = cli.build_parser().parse_args(['tunnels', 'list', '--json'])
    assert cli.cmd_tunnels_list(args) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]['hostname'] == 'app.example.com'
    assert rows[0]['status'] == 'stopped'


def test_tunnels_list_shows_short_id(unlocked, capsys):
    _ctrl, cm = unlocked
    tid = cm.add_object('tunnel', {'hostname': 'app.example.com',
                                   'remote_port': '31116',
                                   'local_destination': '127.0.0.1:3000',
                                   'client_device_id': 'self'})
    args = cli.build_parser().parse_args(['tunnels', 'list'])
    assert cli.cmd_tunnels_list(args) == 0
    out = capsys.readouterr().out
    assert tid[:8] in out          # usable as an id-prefix reference
    assert tid not in out          # full uuid stays in --json only


def test_start_requires_name_or_all(capsys):
    # No unlock needed — arg validation precedes context build
    for argv in (['tunnels', 'start'], ['start'], ['stop']):
        args = cli.build_parser().parse_args(argv)
        assert args.func(args) == cli.EXIT_USAGE
    assert 'provide a tunnel name or --all' in capsys.readouterr().err


def test_tunnels_start_validation_error(unlocked, capsys):
    ctrl, cm = unlocked
    # Unassigned tunnel (different client) — start_tunnel must refuse
    cm.add_object('tunnel', {'hostname': 'app.example.com',
                             'server_id': 'nonexistent',
                             'local_destination': 'h:1',
                             'client_device_id': 'other-device'})
    args = cli.build_parser().parse_args(['tunnels', 'start', 'app.example.com'])
    ctrl.tunnel_manager = cli.TunnelManager(ctrl, start_monitor=False)
    rc = cli.cmd_tunnels_start(args)
    out = capsys.readouterr().out
    assert rc == cli.EXIT_PARTIAL
    assert 'assigned to' in out


def test_status_json_shape(unlocked, capsys):
    _ctrl, cm = unlocked
    cm.add_object('tunnel', {'hostname': 'app.example.com',
                             'client_device_id': 'self'})
    args = cli.build_parser().parse_args(['status', '--json'])
    assert cli.cmd_status(args) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['daemon']['running'] is False
    assert out['tunnels'] == {'stopped': 1}
    assert 'version' in out


def test_export_whitelist(unlocked, tmp_path, capsys):
    _ctrl, cm = unlocked
    dest = tmp_path / 'backup.zip'
    args = cli.build_parser().parse_args(['export', str(dest)])
    assert cli.cmd_export(args) == 0
    names = zipfile.ZipFile(dest).namelist()
    assert any(n.startswith('SyncData/') for n in names)
    assert not any(n.startswith('frp/') or n.startswith('syncthing_config/')
                   for n in names)


def test_apply_dry_run_lists_ops(unlocked, tmp_path, capsys):
    _ctrl, cm = unlocked
    cfg = tmp_path / 'n.toml'
    cfg.write_text(
        'version = 1\n[[server]]\nname = "v"\nip_address = "1.2.3.4"\n'
        'admin_user = "a"\n')
    args = cli.build_parser().parse_args(['apply', str(cfg), '--dry-run'])
    assert cli.cmd_apply(args) == 0
    out = capsys.readouterr().out
    assert 'add' in out and 'v' in out
    assert cm.get_servers() == []  # dry-run wrote nothing


def test_apply_invalid_file_usage_exit(unlocked, tmp_path, capsys):
    _ctrl, cm = unlocked
    cfg = tmp_path / 'bad.toml'
    cfg.write_text('version = 42\n')
    args = cli.build_parser().parse_args(['apply', str(cfg)])
    assert cli.cmd_apply(args) == cli.EXIT_USAGE


def test_auth_status_sources(appdata, monkeypatch, capsys):
    monkeypatch.delenv(nn_secrets.ENV_PASSWORD, raising=False)
    monkeypatch.setattr(nn_secrets, 'get_from_keyring', lambda: 'kr')
    args = cli.build_parser().parse_args(['auth', 'status', '--json'])
    assert cli.cmd_auth_status(args) == 0
    assert json.loads(capsys.readouterr().out)['source'] == 'os keychain'


def test_auth_login_verifies_password(appdata, monkeypatch, capsys):
    monkeypatch.setenv(nn_secrets.ENV_PASSWORD, 'test-pw')
    stored = {}

    def _fake_set(pw):
        stored['pw'] = pw
        return True, 'ok'

    monkeypatch.setattr(nn_secrets, 'set_in_keyring', _fake_set)
    args = cli.build_parser().parse_args(['auth', 'login'])
    assert cli.cmd_auth_login(args) == 0
    assert stored['pw'] == 'test-pw'


def test_main_returns_exit_code(appdata, monkeypatch):
    monkeypatch.setattr(cli, 'setup_logger', lambda **kw: None)
    assert cli.main(['version']) == 0
