"""Tests for the `nn apply` config-file engine."""
import os

import pytest

from controllers import configfile
from controllers.config_manager import ConfigManager
from controllers.configfile import ConfigFileError


class FakeCtrl:
    def __init__(self, device_id='device-self'):
        self.device_id = device_id
        self.divergence_calls = []

    def get_my_device_id(self):
        return self.device_id

    def get_my_device_name(self):
        return "Self"

    def notify_config_divergence(self, names):
        self.divergence_calls.append(list(names))


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr(
        'controllers.config_manager.get_app_data_dir', lambda: str(tmp_path))
    monkeypatch.setattr(
        'utils.crypto.get_app_data_dir', lambda: str(tmp_path))
    cm = ConfigManager(FakeCtrl())
    ok, _rk = cm.unlock_with_password("test-pw")
    assert ok
    return cm


def _write(tmp_path, text):
    p = tmp_path / "nerazimnet.toml"
    p.write_text(text, encoding='utf-8')
    return str(p)


SERVER = '''\
[[server]]
name = "vps-01"
ip_address = "203.0.113.10"
admin_user = "admin"
transport = "quic"
'''

TUNNEL = '''\
[[tunnel]]
hostname = "app.example.com"
server = "vps-01"
local_destination = "127.0.0.1:3000"
started = true
'''


# --- loading / interpolation -------------------------------------------

def test_env_interpolation(tmp_path, monkeypatch):
    monkeypatch.setenv('NN_TEST_PASS', 's3cret')
    path = _write(tmp_path, TUNNEL + 'auth_user = "u"\n'
                  'auth_password = "${NN_TEST_PASS}"\n')
    doc = configfile.load_config(path)
    assert doc['tunnel'][0]['auth_password'] == 's3cret'


def test_missing_env_var_rejected(tmp_path):
    path = _write(tmp_path, 'version = 1\n[[tunnel]]\n'
                  'hostname = "x.example.com"\nserver = "v"\n'
                  'local_destination = "h:1"\n'
                  'auth_user = "u"\nauth_password = "${NN_DEF_MISSING}"\n')
    with pytest.raises(ConfigFileError, match='NN_DEF_MISSING'):
        configfile.load_config(path)


def test_unknown_version_rejected(tmp_path):
    path = _write(tmp_path, 'version = 99\n')
    with pytest.raises(ConfigFileError, match='version'):
        configfile.load_config(path)


def test_unknown_top_level_key_rejected(tmp_path):
    path = _write(tmp_path, 'version = 1\n[device]\nname = "x"\n')
    with pytest.raises(ConfigFileError, match='device'):
        configfile.load_config(path)


# --- normalization / validation ----------------------------------------

def _norm_ctx():
    return dict(servers_by_name={'vps-01': 'srv-1'},
                servers_by_id={'srv-1': {}},
                my_device_id='device-self',
                clients_by_name={}, existing_tunnels=[], claimed_ports=set())


def test_server_requires_admin_user():
    with pytest.raises(ConfigFileError, match='admin_user'):
        configfile.norm_server({'name': 'v', 'ip_address': '1.2.3.4'}, 0)


def test_server_transport_whitelist():
    with pytest.raises(ConfigFileError, match='transport'):
        configfile.norm_server(
            {'name': 'v', 'ip_address': '1.2.3.4',
             'admin_user': 'a', 'transport': 'dtls'}, 0)


def test_tunnel_hostname_pattern():
    with pytest.raises(ConfigFileError, match='hostname'):
        configfile.norm_tunnel(
            {'hostname': 'bad host!', 'server': 'vps-01',
             'local_destination': 'h:1'}, 0, **_norm_ctx())


def test_tunnel_wildcard_requires_star():
    with pytest.raises(ConfigFileError, match=r'\*\.'):
        configfile.norm_tunnel(
            {'hostname': 'plain.example.com', 'server': 'vps-01',
             'route_type': 'wildcard', 'local_destination': 'h:1'},
            0, **_norm_ctx())


def test_tunnel_star_requires_wildcard():
    with pytest.raises(ConfigFileError, match='wildcard'):
        configfile.norm_tunnel(
            {'hostname': '*.example.com', 'server': 'vps-01',
             'local_destination': 'h:1'}, 0, **_norm_ctx())


def test_tunnel_auth_pair_rule():
    with pytest.raises(ConfigFileError, match='basic auth'):
        configfile.norm_tunnel(
            {'hostname': 'a.example.com', 'server': 'vps-01',
             'local_destination': 'h:1', 'auth_user': 'only-user'},
            0, **_norm_ctx())


def test_tunnel_bad_allowed_ip():
    with pytest.raises(ConfigFileError, match='allowed_ips'):
        configfile.norm_tunnel(
            {'hostname': 'a.example.com', 'server': 'vps-01',
             'local_destination': 'h:1', 'allowed_ips': 'not-an-ip'},
            0, **_norm_ctx())


def test_tunnel_rate_limit_normalized():
    t = configfile.norm_tunnel(
        {'hostname': 'a.example.com', 'server': 'vps-01',
         'local_destination': 'h:1', 'rate_limit': 25}, 0, **_norm_ctx())
    assert t['rate_limit'] == '25r/s'


def test_tunnel_remote_port_autoallocated():
    ctx = _norm_ctx()
    ctx['existing_tunnels'] = [{'server_id': 'srv-1', 'remote_port': '11013',
                              'extra_ports': 'raw:11020:h:1'}]
    t = configfile.norm_tunnel(
        {'hostname': 'a.example.com', 'server': 'vps-01',
         'local_destination': 'h:1'}, 0, **ctx)
    assert t['remote_port'] == '11021'


def test_tunnel_local_route_clears_destination():
    t = configfile.norm_tunnel(
        {'hostname': 'svc.local', 'server': 'vps-01', 'route_type': 'local',
         'remote_port': 8080, 'local_destination': 'h:1'}, 0, **_norm_ctx())
    assert t['local_destination'] == ''


def test_tunnel_client_this_resolves_local():
    t = configfile.norm_tunnel(
        {'hostname': 'a.example.com', 'server': 'vps-01',
         'local_destination': 'h:1', 'client': 'this'}, 0, **_norm_ctx())
    assert t['client_device_id'] == 'device-self'


# --- plan / execute ----------------------------------------------------

def test_plan_adds_new_objects(config):
    cm = config
    cm.add_object('server', {'name': 'vps-01', 'ip_address': '203.0.113.10',
                           'admin_user': 'admin'})
    doc = {'server': [], 'tunnel': [
        {'hostname': 'app.example.com', 'server': 'vps-01',
         'local_destination': '127.0.0.1:3000', 'started': True}]}
    ops, _ds, dt = configfile.plan(cm, doc, 'device-self')
    assert ops == [('add', 'tunnel', 'app.example.com', dt[0])]
    assert dt[0]['server_id'] == cm.get_servers()[0]['id']


def test_plan_unchanged_when_matching(config):
    cm = config
    cm.add_object('server', {'name': 'vps-01', 'ip_address': '203.0.113.10',
                           'admin_user': 'admin', 'transport': 'quic'})
    doc = {'server': [{'name': 'vps-01', 'ip_address': '203.0.113.10',
                       'admin_user': 'admin', 'transport': 'quic'}],
           'tunnel': []}
    ops, _ds, _dt = configfile.plan(cm, doc, 'device-self')
    assert [o[0] for o in ops] == ['unchanged']


def test_plan_detects_update(config):
    cm = config
    cm.add_object('server', {'name': 'vps-01', 'ip_address': '203.0.113.10',
                           'admin_user': 'admin', 'transport': 'quic'})
    doc = {'server': [{'name': 'vps-01', 'ip_address': '203.0.113.10',
                       'admin_user': 'admin', 'transport': 'tcp'}],
           'tunnel': []}
    ops, _ds, _dt = configfile.plan(cm, doc, 'device-self')
    assert ops[0][0] == 'update'
    assert ops[0][3]['transport'] == 'tcp'


def test_started_preserves_other_devices(config):
    cm = config
    sid = cm.add_object('server', {'name': 'vps-01',
                                   'ip_address': '1.2.3.4', 'admin_user': 'a'})
    tid = cm.add_object('tunnel', {
        'hostname': 'app.example.com', 'server_id': sid,
        'local_destination': 'h:1', 'client_device_id': 'device-self',
        'auto_start_on_device_ids': ['other-device', 'device-self']})
    doc = {'server': [], 'tunnel': [
        {'hostname': 'app.example.com', 'server': 'vps-01',
         'local_destination': 'h:1', 'started': False}]}
    ops, _ds, _dt = configfile.plan(cm, doc, 'device-self')
    assert ops[0][0] == 'update'
    assert ops[0][3]['auto_start_on_device_ids'] == ['other-device']


def test_prune_gated_by_section(config):
    cm = config
    cm.add_object('server', {'name': 'extra', 'ip_address': '9.9.9.9',
                             'admin_user': 'a'})
    # File has no [[server]] key at all → nothing pruned
    ops = configfile.prune_ops(cm, {'server': [], 'tunnel': []} if False
                                 else {'tunnel': []})
    assert ops == []
    # Explicit empty [[server]] section → prune servers
    ops = configfile.prune_ops(cm, {'server': [], 'tunnel': []})
    assert [o[2] for o in ops] == ['extra']


def test_execute_resolves_file_server_refs(config):
    cm = config
    doc = {'server': [{'name': 'vps-01', 'ip_address': '203.0.113.10',
                       'admin_user': 'admin'}],
           'tunnel': [{'hostname': 'app.example.com', 'server': 'vps-01',
                       'local_destination': '127.0.0.1:3000', 'started': True}]}
    ops, ds, dt = configfile.plan(cm, doc, 'device-self')
    summary = configfile.execute(cm, ops, ds, dt, 'device-self')
    tunnels = cm.get_tunnels()
    servers = cm.get_servers()
    assert len(servers) == 1 and len(tunnels) == 1
    assert tunnels[0]['server_id'] == servers[0]['id']
    assert tunnels[0]['auto_start_on_device_ids'] == ['device-self']
    assert 'started' not in tunnels[0]  # apply-time flag not stored
    assert summary['start'] == [tunnels[0]['id']]
    assert ('server', 'vps-01') in summary['added']


def test_execute_update_idempotent(config):
    cm = config
    doc = {'server': [{'name': 'vps-01', 'ip_address': '203.0.113.10',
                       'admin_user': 'admin'}], 'tunnel': []}
    ops, ds, dt = configfile.plan(cm, doc, 'device-self')
    configfile.execute(cm, ops, ds, dt, 'device-self')
    ops2, ds2, dt2 = configfile.plan(cm, doc, 'device-self')
    assert [o[0] for o in ops2] == ['unchanged']
