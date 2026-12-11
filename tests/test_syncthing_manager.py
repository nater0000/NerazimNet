"""Unit tests for SyncthingManager's sync-listener port management."""
import os
import sys
import socket
import xml.etree.ElementTree as ET

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from controllers.syncthing_manager import SyncthingManager


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr('controllers.syncthing_manager.get_app_data_dir',
                        lambda: str(tmp_path))
    return SyncthingManager(controller=None)


CONFIG_TMPL = """<?xml version="1.0" encoding="UTF-8"?>
<configuration version="37">
    <folder id="nerazimnet-config" label="NerazimNetConfig" path="SyncData" />
    <gui enabled="true"><apikey>TESTKEY</apikey></gui>
    <options>
{listen}
        <relaysEnabled>true</relaysEnabled>
    </options>
</configuration>
"""


def _write_config(config_dir, listen):
    os.makedirs(config_dir, exist_ok=True)
    path = os.path.join(config_dir, 'config.xml')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(CONFIG_TMPL.format(listen=listen))
    return path


def _listen_addrs(config_xml):
    root = ET.parse(config_xml).getroot()
    return [(n.text or '').strip() for n in root.findall('.//options/listenAddress')]


class TestExistingListenPort:
    def test_stock_default_returns_none(self, manager, tmp_path):
        cfg = _write_config(str(tmp_path), '        <listenAddress>default</listenAddress>\n')
        assert manager._existing_listen_port(cfg) is None

    def test_stock_22000_returns_none(self, manager, tmp_path):
        cfg = _write_config(
            str(tmp_path),
            '        <listenAddress>tcp://0.0.0.0:22000</listenAddress>\n'
            '        <listenAddress>quic://0.0.0.0:22000</listenAddress>\n')
        assert manager._existing_listen_port(cfg) is None

    def test_custom_port_detected(self, manager, tmp_path):
        cfg = _write_config(
            str(tmp_path),
            '        <listenAddress>tcp://0.0.0.0:22210</listenAddress>\n'
            '        <listenAddress>quic://0.0.0.0:22210</listenAddress>\n')
        assert manager._existing_listen_port(cfg) == 22210

    def test_missing_config_returns_none(self, manager, tmp_path):
        assert manager._existing_listen_port(str(tmp_path / 'nope.xml')) is None


class TestWriteListenAddresses:
    def test_default_replaced_relay_kept(self, manager, tmp_path):
        relay = 'dynamic+https://relays.syncthing.net:443/endpoint'
        cfg = _write_config(
            str(tmp_path),
            '        <listenAddress>default</listenAddress>\n'
            f'        <listenAddress>{relay}</listenAddress>\n')
        manager._write_listen_addresses(cfg, 22210)
        addrs = _listen_addrs(cfg)
        assert 'tcp://0.0.0.0:22210' in addrs
        assert 'quic://0.0.0.0:22210' in addrs
        assert relay in addrs
        assert 'default' not in addrs

    def test_old_custom_port_replaced(self, manager, tmp_path):
        cfg = _write_config(
            str(tmp_path),
            '        <listenAddress>tcp://0.0.0.0:22000</listenAddress>\n'
            '        <listenAddress>quic://0.0.0.0:22000</listenAddress>\n')
        manager._write_listen_addresses(cfg, 22215)
        addrs = _listen_addrs(cfg)
        assert addrs == ['tcp://0.0.0.0:22215', 'quic://0.0.0.0:22215']

    def test_no_listen_nodes_gets_pair(self, manager, tmp_path):
        cfg = _write_config(str(tmp_path), '')
        manager._write_listen_addresses(cfg, 22210)
        assert _listen_addrs(cfg) == ['tcp://0.0.0.0:22210',
                                      'quic://0.0.0.0:22210']

    def test_default_alone_restores_relay(self, manager, tmp_path):
        # 'default' expands to tcp+quic+relay upstream — replacing it
        # must not silently drop inbound-via-relay on fresh installs.
        cfg = _write_config(str(tmp_path),
                            '        <listenAddress>default</listenAddress>\n')
        manager._write_listen_addresses(cfg, 22210)
        addrs = _listen_addrs(cfg)
        assert 'tcp://0.0.0.0:22210' in addrs
        assert 'quic://0.0.0.0:22210' in addrs
        assert SyncthingManager.RELAY_ADDRESS in addrs


class TestPortScan:
    def test_finds_free_port(self, manager):
        port = manager._free_listen_port()
        assert port is not None and port >= manager.SYNC_LISTEN_BASE

    def test_skips_occupied(self, manager):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(('', manager.SYNC_LISTEN_BASE))
        s.listen(1)
        try:
            port = manager._free_listen_port()
            assert port > manager.SYNC_LISTEN_BASE
        finally:
            s.close()

    def test_existing_port_reused_when_free(self, manager, tmp_path):
        config_dir = os.path.join(str(tmp_path), 'syncthing_config')
        cfg = _write_config(
            config_dir,
            '        <listenAddress>tcp://0.0.0.0:22212</listenAddress>\n'
            '        <listenAddress>quic://0.0.0.0:22212</listenAddress>\n')
        assert manager._prepare_listen_port(config_dir) == 22212
        # Untouched — same addrs
        assert 'tcp://0.0.0.0:22212' in _listen_addrs(cfg)

    def test_stock_config_patched(self, manager, tmp_path):
        config_dir = os.path.join(str(tmp_path), 'syncthing_config')
        cfg = _write_config(config_dir, '        <listenAddress>default</listenAddress>\n')
        port = manager._prepare_listen_port(config_dir)
        assert port >= manager.SYNC_LISTEN_BASE
        addrs = _listen_addrs(cfg)
        assert f'tcp://0.0.0.0:{port}' in addrs
        assert f'quic://0.0.0.0:{port}' in addrs

    def test_fresh_install_returns_port_no_file_write(self, manager, tmp_path):
        config_dir = os.path.join(str(tmp_path), 'syncthing_config')
        os.makedirs(config_dir)
        port = manager._prepare_listen_port(config_dir)
        assert port >= manager.SYNC_LISTEN_BASE
        assert not os.path.exists(os.path.join(config_dir, 'config.xml'))


class FakeApi:
    def __init__(self, listen):
        self._config = {'options': {'listenAddresses': listen}}

    class _System:
        def __init__(self, outer): self._o = outer
        def config(self): return self._o._config
        def set_config(self, cfg): self._o._config = cfg

    @property
    def system(self): return self._System(self)


class TestApplyListenAddresses:
    def test_rewrites_stock_via_rest(self, manager):
        manager.api_client = FakeApi(['default'])
        manager._listen_port = 22210
        manager._apply_listen_addresses()
        addrs = manager.api_client._config['options']['listenAddresses']
        assert addrs[:2] == ['tcp://0.0.0.0:22210', 'quic://0.0.0.0:22210']

    def test_idempotent(self, manager):
        want = ['tcp://0.0.0.0:22210', 'quic://0.0.0.0:22210']
        manager.api_client = FakeApi(list(want))
        manager._listen_port = 22210
        manager._apply_listen_addresses()
        assert manager.api_client._config['options']['listenAddresses'] == want

    def test_relay_address_preserved(self, manager):
        relay = 'dynamic+https://relays.syncthing.net:443/endpoint'
        manager.api_client = FakeApi(['default', relay])
        manager._listen_port = 22210
        manager._apply_listen_addresses()
        addrs = manager.api_client._config['options']['listenAddresses']
        assert relay in addrs and 'default' not in addrs

    def test_default_alone_restores_relay_rest(self, manager):
        manager.api_client = FakeApi(['default'])
        manager._listen_port = 22210
        manager._apply_listen_addresses()
        addrs = manager.api_client._config['options']['listenAddresses']
        assert SyncthingManager.RELAY_ADDRESS in addrs

    def test_no_port_noop(self, manager):
        manager.api_client = FakeApi(['default'])
        manager._listen_port = 0
        manager._apply_listen_addresses()
        assert manager.api_client._config['options']['listenAddresses'] == ['default']


@pytest.mark.skipif(sys.platform != 'win32',
                    reason='only the Windows syncthing.exe is bundled in-repo')
class TestGenerateConfig:
    def test_fresh_install_pipeline(self, manager, tmp_path):
        config_dir = os.path.join(str(tmp_path), 'syncthing_config')
        manager.syncthing_exe_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            'resources', 'syncthing', 'syncthing.exe')
        os.makedirs(config_dir)
        manager._ensure_generated_config(config_dir)
        cfg = os.path.join(config_dir, 'config.xml')
        assert os.path.exists(cfg)
        # generate --no-port-probing yields 'default' → our rewrite path
        assert 'default' in _listen_addrs(cfg)
        port = manager._prepare_listen_port(config_dir)
        assert port >= manager.SYNC_LISTEN_BASE
        addrs = _listen_addrs(cfg)
        assert f'tcp://0.0.0.0:{port}' in addrs
        assert SyncthingManager.RELAY_ADDRESS in addrs
        assert 'default' not in addrs

    def test_generate_skipped_when_config_exists(self, manager, tmp_path):
        config_dir = os.path.join(str(tmp_path), 'syncthing_config')
        cfg = _write_config(config_dir, '        <listenAddress>default</listenAddress>\n')
        before = os.path.getmtime(cfg)
        manager._ensure_generated_config(config_dir)
        assert os.path.getmtime(cfg) == before  # untouched
