"""Unit tests for TunnelManager — config generation, reconcile, state recovery."""
import json
import os
import sys
import time

try:
    import tomllib
except ImportError:
    import toml as tomllib

import pytest

from conftest import FakeController, make_server, make_tunnel, FAKE_FRPC, free_port


def _toml_text(manager, server_id='srv1'):
    path = os.path.join(manager.frp_config_dir, f'frpc_{server_id}.toml')
    with open(path, 'r', encoding='utf-8') as f:
        return f.read()


class TestConfigGeneration:
    def test_builds_proxies_and_webserver(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        manager.desired_tunnels.add('tun1')
        # Pin the admin port — allocation skips ports in live use, which
        # made this test fail whenever a real frpc was running locally.
        # Stub the probes so a real listener can't force reallocation.
        manager._admin_ports['srv1'] = 7400
        manager._admin_port_free = lambda port: True
        manager._admin_port_is_ours = lambda sid, port: True
        content = manager._build_frpc_config('srv1', '10.0.0.1', 'tok')
        assert 'serverAddr = "10.0.0.1"' in content
        assert 'token = "tok"' in content
        assert 'protocol = "quic"' in content
        assert 'port = 7400' in content          # admin api port
        assert 'name = "tun1"' in content
        assert 'localPort = 3000' in content
        assert 'remotePort = 8443' in content

    def test_admin_api_auth_rendered_and_stable(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        manager.desired_tunnels.add('tun1')
        content = manager._build_frpc_config('srv1', '10.0.0.1', 'tok')
        assert 'user = "nerazim"' in content
        import re
        m = re.search(r'password = "([^"]+)"', content)
        assert m and len(m.group(1)) >= 20
        # same password across re-renders; different per server
        assert m.group(1) in manager._build_frpc_config('srv1', '10.0.0.1', 'tok')
        assert m.group(1) not in manager._build_frpc_config('srv2', '10.0.0.2', 'tok')

    def test_extra_ports_render_as_sibling_proxies(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(),
                     'tun1': make_tunnel(extra_ports='7880:localhost:7880, udp:7881:localhost:7881')}
        manager.desired_tunnels.add('tun1')
        content = manager._build_frpc_config('srv1', '10.0.0.1', 'tok')
        assert 'name = "tun1-x7880"' in content
        assert 'name = "tun1-x7881"' in content
        assert 'type = "udp"' in content

    def test_extra_port_range_renders_range_proxy(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(),
                     'tun1': make_tunnel(extra_ports='udp:50000-50020:localhost:50000-50020')}
        manager.desired_tunnels.add('tun1')
        content = manager._build_frpc_config('srv1', '10.0.0.1', 'tok')
        assert 'name = "range:tun1-x50000"' in content
        assert 'localPort = "50000-50020"' in content
        assert 'remotePort = "50000-50020"' in content
        assert 'type = "udp"' in content

    def test_extra_port_range_allows_offset_local_range(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(),
                     'tun1': make_tunnel(extra_ports='tcp:6000-6002:localhost:7000-7002')}
        manager.desired_tunnels.add('tun1')
        content = manager._build_frpc_config('srv1', '10.0.0.1', 'tok')
        assert 'name = "range:tun1-x6000"' in content
        assert 'localPort = "7000-7002"' in content
        assert 'remotePort = "6000-6002"' in content

    def test_extra_port_range_rejects_mismatched_lengths(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(),
                     'tun1': make_tunnel(extra_ports='udp:50000-50020:localhost:50000-50005')}
        manager.desired_tunnels.add('tun1')
        content = manager._build_frpc_config('srv1', '10.0.0.1', 'tok')
        assert 'range:' not in content

    def test_extra_port_range_rejects_http_scheme(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(),
                     'tun1': make_tunnel(extra_ports='8000-8010:localhost:8000-8010')}
        manager.desired_tunnels.add('tun1')
        content = manager._build_frpc_config('srv1', '10.0.0.1', 'tok')
        assert 'range:' not in content
        assert '-x8000' not in content

    def test_local_route_needs_no_proxy(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel(route_type='local')}
        manager.desired_tunnels.add('tun1')
        content = manager._build_frpc_config('srv1', '10.0.0.1', 'tok')
        assert '[[proxies]]' not in content

    def test_tunnel_for_other_device_is_skipped(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel(device='device-other')}
        manager.desired_tunnels.add('tun1')
        content = manager._build_frpc_config('srv1', '10.0.0.1', 'tok')
        assert '[[proxies]]' not in content


class TestReconcile:
    def test_start_writes_toml_and_ensures_daemon(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        ok, _ = manager.start_tunnel('tun1')
        assert ok
        path = os.path.join(manager.frp_config_dir, 'frpc_srv1.toml')
        assert os.path.exists(path)
        assert manager._test_calls['ensure'], "daemon service was never ensured"
        # desired state persisted for reboot/daemon restore
        desired = json.load(open(manager._desired_state_path()))
        assert 'tun1' in desired['tunnels']

    def test_stop_removes_toml(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        manager.start_tunnel('tun1')
        path = os.path.join(manager.frp_config_dir, 'frpc_srv1.toml')
        assert os.path.exists(path)
        manager.stop_tunnel('tun1')
        assert not os.path.exists(path)

    def test_unprovisioned_server_rejects_start(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(provisioned=False), 'tun1': make_tunnel()}
        ok, msg = manager.start_tunnel('tun1')
        assert not ok
        assert 'not been provisioned' in msg
        assert 'tun1' not in manager.desired_tunnels

    def test_unprovisioned_server_allows_local_route(self, manager):
        # 'local' routes only need Nginx — no frps required.
        c = manager.controller
        c.objects = {'srv1': make_server(provisioned=False),
                     'tun1': make_tunnel(route_type='local')}
        ok, _ = manager.start_tunnel('tun1')
        assert ok

    def test_no_token_writes_nothing(self, manager):
        manager.controller.credentials = {}
        manager.controller.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        ok, msg = manager.start_tunnel('tun1')
        assert not ok
        assert not os.path.exists(os.path.join(manager.frp_config_dir, 'frpc_srv1.toml'))

    def test_changed_config_triggers_reload_when_api_up(self, manager, monkeypatch):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        manager.start_tunnel('tun1')
        # Pretend the daemon's admin API answered a probe
        manager.frp_daemons['srv1']['api_up'] = True
        reloads = []
        monkeypatch.setattr(manager, '_reload_daemon',
                            lambda sid, path: reloads.append((sid, path)) or True)
        c.objects['tun1']['remote_port'] = '9999'
        manager._reconcile()
        assert reloads and reloads[0][0] == 'srv1'


class TestStateRecovery:
    def test_recovers_admin_port_and_desired_set(self, tmp_path):
        from controllers.tunnel_manager import TunnelManager
        toml = tmp_path / 'frpc_srv9.toml'
        toml.write_text(
            'serverAddr = "1.2.3.4"\n[webServer]\naddr = "127.0.0.1"\n'
            'port = 7411\nuser = "nerazim"\npassword = "pw123secret"\n')
        (tmp_path / 'desired.json').write_text(json.dumps({'tunnels': ['tunA', 'tunB']}))
        tm = TunnelManager(FakeController(), frp_config_dir=str(tmp_path),
                           ensure_daemon=lambda: True,
                           frpc_command=[sys.executable, FAKE_FRPC],
                           start_monitor=False)
        assert tm.frp_daemons['srv9']['admin_port'] == 7411
        assert tm._admin_creds['srv9'] == 'pw123secret'
        assert tm.desired_tunnels == {'tunA', 'tunB'}
        # next allocation doesn't collide with the recovered port
        assert tm._alloc_admin_port('srv_other') != 7411


class TestStatusMapping:
    def test_statuses_from_api(self, manager, monkeypatch):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        manager.start_tunnel('tun1')
        manager.frp_daemons['srv1']['api_up'] = True
        manager.proxy_statuses = {'tun1': {'name': 'tun1', 'status': 'running'}}
        statuses = manager.get_tunnel_statuses()
        assert statuses['tun1']['status'] == 'running'

    def test_not_desired_shows_stopped(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        statuses = manager.get_tunnel_statuses()
        assert statuses['tun1']['status'] == 'stopped'

    def test_other_device_shows_disabled(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel(device='device-other')}
        statuses = manager.get_tunnel_statuses()
        assert statuses['tun1']['status'] == 'disabled'

    def test_notifies_once_on_drop_then_reconnect(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        notes = []
        c.show_notification = lambda title, msg: notes.append((title, msg))
        manager.start_tunnel('tun1')
        manager.frp_daemons['srv1']['api_up'] = True

        # Baseline: running — no notification for the first observation
        manager.proxy_statuses = {'tun1': {'name': 'tun1', 'status': 'running'}}
        manager.get_tunnel_statuses()
        assert notes == []

        # Drop: running -> error notifies once, not on repeated polls
        manager.proxy_statuses = {'tun1': {'name': 'tun1', 'status': 'error', 'err': 'dial fail'}}
        manager.get_tunnel_statuses()
        manager.get_tunnel_statuses()
        assert [t for t, _ in notes] == ['Tunnel down']

        # Reconnect: error -> running notifies
        manager.proxy_statuses = {'tun1': {'name': 'tun1', 'status': 'running'}}
        manager.get_tunnel_statuses()
        assert [t for t, _ in notes] == ['Tunnel down', 'Tunnel reconnected']


class TestNativeHealthCheck:
    """frpc's built-in healthCheck replaces the local socket probe: the
    generated config enables it, and its 'check failed' phase maps to the
    dashboard warning."""

    def test_main_proxy_has_healthcheck(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        manager.desired_tunnels.add('tun1')
        content = manager._build_frpc_config('srv1', '10.0.0.1', 'tok')
        assert '[proxies.healthCheck]' in content
        assert 'type = "tcp"' in content

    def test_udp_and_range_proxies_skip_healthcheck(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(),
                     'tun1': make_tunnel(
                         extra_ports='udp:7881:localhost:7881, raw:7882:localhost:7882')}
        manager.desired_tunnels.add('tun1')
        content = manager._build_frpc_config('srv1', '10.0.0.1', 'tok')
        proxies = tomllib.loads(content)['proxies']
        by_name = {p['name']: p for p in proxies}
        assert 'healthCheck' in by_name['tun1']
        assert 'healthCheck' in by_name['tun1-x7882']  # raw/tcp gets checked
        assert 'healthCheck' not in by_name['tun1-x7881']  # udp can't

    def test_check_failed_phase_shows_warning(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel(local='localhost:3000')}
        manager.start_tunnel('tun1')
        manager.frp_daemons['srv1']['api_up'] = True
        manager.proxy_statuses = {'tun1': {'name': 'tun1', 'status': 'check failed'}}
        statuses = manager.get_tunnel_statuses()
        assert statuses['tun1']['status'] == 'warning'
        assert '3000' in statuses['tun1']['message']
        assert 'not listening' in statuses['tun1']['message']

    def test_proxy_error_still_error(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        manager.start_tunnel('tun1')
        manager.frp_daemons['srv1']['api_up'] = True
        manager.proxy_statuses = {'tun1': {'name': 'tun1', 'status': 'error', 'err': 'dial fail'}}
        statuses = manager.get_tunnel_statuses()
        assert statuses['tun1']['status'] == 'error'
        assert statuses['tun1']['message'] == 'dial fail'


class TestRouteHealthAndStats:
    """End-to-end HTTPS probe (latency/status) + drop counters."""

    def _setup_running_tunnel(self, manager, **kw):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel(**kw)}
        manager.start_tunnel('tun1')
        manager.frp_daemons['srv1']['api_up'] = True
        manager.proxy_statuses = {'tun1': {'name': 'tun1', 'status': 'running'}}

    class _Resp:
        def __init__(self, code):
            self.status_code = code

    def test_e2e_latency_appears_in_message(self, manager, monkeypatch):
        import controllers.tunnel_manager as tm_mod
        monkeypatch.setattr(tm_mod.requests, 'head', lambda *a, **k: self._Resp(200))
        self._setup_running_tunnel(manager)
        manager._check_route_health()
        assert manager.route_health['tun1']['ok'] is True
        assert manager.route_health['tun1']['code'] == 200
        assert manager.route_health['tun1']['latency_ms'] is not None
        statuses = manager.get_tunnel_statuses()
        assert statuses['tun1']['status'] == 'running'
        assert 'ms' in statuses['tun1']['message']

    def test_e2e_502_while_running_shows_edge(self, manager, monkeypatch):
        import controllers.tunnel_manager as tm_mod
        monkeypatch.setattr(tm_mod.requests, 'head', lambda *a, **k: self._Resp(502))
        self._setup_running_tunnel(manager)
        manager._check_route_health()
        assert manager.route_health['tun1']['ok'] is False
        statuses = manager.get_tunnel_statuses()
        assert statuses['tun1']['status'] == 'edge'
        assert '502' in statuses['tun1']['message']

    def test_e2e_unreachable_shows_edge(self, manager, monkeypatch):
        import controllers.tunnel_manager as tm_mod
        import requests as real_requests
        def boom(*a, **k):
            raise real_requests.ConnectionError('nope')
        monkeypatch.setattr(tm_mod.requests, 'head', boom)
        self._setup_running_tunnel(manager)
        manager._check_route_health()
        statuses = manager.get_tunnel_statuses()
        assert statuses['tun1']['status'] == 'edge'
        assert 'unreachable' in statuses['tun1']['message']

    def test_401_counts_as_healthy(self, manager, monkeypatch):
        # A basic-auth gate answers 401 — the route itself works.
        import controllers.tunnel_manager as tm_mod
        monkeypatch.setattr(tm_mod.requests, 'head', lambda *a, **k: self._Resp(401))
        self._setup_running_tunnel(manager)
        manager._check_route_health()
        assert manager.route_health['tun1']['ok'] is True

    def test_wildcard_route_skipped(self, manager, monkeypatch):
        import controllers.tunnel_manager as tm_mod
        calls = []
        monkeypatch.setattr(tm_mod.requests, 'head',
                            lambda *a, **k: calls.append(a) or self._Resp(200))
        self._setup_running_tunnel(manager, hostname='*.lab.example.com')
        manager._check_route_health()
        assert calls == []
        assert 'tun1' not in manager.route_health

    def test_drops_counted_on_running_to_error(self, manager):
        self._setup_running_tunnel(manager)
        manager.get_tunnel_statuses()  # baseline: running
        manager.proxy_statuses = {'tun1': {'name': 'tun1', 'status': 'error', 'err': 'x'}}
        manager.get_tunnel_statuses()
        manager.get_tunnel_statuses()  # repeated error — still one drop
        assert manager.tunnel_stats['tun1']['drops'] == 1
        manager.proxy_statuses = {'tun1': {'name': 'tun1', 'status': 'running'}}
        manager.get_tunnel_statuses()
        manager.proxy_statuses = {'tun1': {'name': 'tun1', 'status': 'error', 'err': 'x'}}
        manager.get_tunnel_statuses()
        assert manager.tunnel_stats['tun1']['drops'] == 2


class TestTransportHealth:
    """Transport-fallback chain: latch, reset, and api-down convergence."""

    def _desired(self, manager):
        manager.controller.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        manager.desired_tunnels.add('tun1')

    def test_dead_final_survives_api_down_poll(self, manager, monkeypatch):
        """The latch must not be erased by api-down polls — that was the
        frozen-(0s)/no-error bug."""
        self._desired(manager)
        port = free_port()  # closed -> conn refused -> api down
        manager.frp_daemons['srv1'] = {'admin_port': port, 'api_up': False}
        manager._transport_dead_final.add('srv1')
        manager._unreachable_reason['srv1'] = 'boom'
        manager._api_down_since['srv1'] = time.time() - 10
        probes = []
        monkeypatch.setattr(manager, '_frps_port_reachable',
                            lambda s: probes.append(s) or False)
        manager._poll_proxy_statuses()
        assert 'srv1' in manager._transport_dead_final
        # already latched — the convergence probe must not re-run
        assert probes == []

    def test_api_down_probe_waits_for_fail_window(self, manager, monkeypatch):
        """A respawn window is ~5-15s of api downtime — probing at 5s
        re-latches dead_final over a fresh retry. Must wait FAIL_S."""
        self._desired(manager)
        port = free_port()
        manager.frp_daemons['srv1'] = {'admin_port': port, 'api_up': False}
        manager._api_down_since['srv1'] = time.time() - 10  # < FAIL_S
        monkeypatch.setattr(manager, '_frps_port_reachable', lambda s: False)
        manager._poll_proxy_statuses()
        assert 'srv1' not in manager._transport_dead_final

    def test_api_down_probe_skips_pending_restart(self, manager, monkeypatch):
        self._desired(manager)
        port = free_port()
        manager.frp_daemons['srv1'] = {'admin_port': port, 'api_up': False}
        manager._api_down_since['srv1'] = time.time() - 60
        manager._transport_restart.add('srv1')
        probes = []
        monkeypatch.setattr(manager, '_frps_port_reachable',
                            lambda s: probes.append(s) or False)
        manager._poll_proxy_statuses()
        assert 'srv1' not in manager._transport_dead_final
        assert probes == []

    def test_api_down_probe_latches_terminal(self, manager, monkeypatch):
        """api down past FAIL_S + dead :7000 -> converge to terminal."""
        self._desired(manager)
        port = free_port()
        manager.frp_daemons['srv1'] = {'admin_port': port, 'api_up': False}
        manager._api_down_since['srv1'] = \
            time.time() - (manager.API_DOWN_FAIL_S + 1)
        monkeypatch.setattr(manager, '_frps_port_reachable', lambda s: False)
        monkeypatch.setattr(manager, '_diagnose_unreachable',
                            staticmethod(lambda s: 'port dead'))
        manager._poll_proxy_statuses()
        assert 'srv1' in manager._transport_dead_final
        assert manager._unreachable_reason['srv1'] == 'port dead'


class TestRetryReset:
    def _desired(self, manager):
        manager.controller.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        manager.desired_tunnels.add('tun1')

    def test_retry_clears_latched_failure(self, manager, monkeypatch):
        """Start on an errored tunnel must reset the whole chain to step 0."""
        self._desired(manager)
        manager._transport_dead_final.add('srv1')
        manager._unreachable_reason['srv1'] = 'dead'
        manager._transport_step['srv1'] = 2
        manager._transport_dead_since['srv1'] = time.time()
        manager._port_dead['srv1'] = True
        manager.frp_daemons['srv1'] = {'api_up': True, 'admin_port': 7400}
        stops = []
        monkeypatch.setattr(manager, '_stop_frpc',
                            lambda sid, path: stops.append(sid) or True)
        monkeypatch.setattr(manager, '_reload_daemon', lambda sid, path: True)
        ok, _ = manager.start_tunnel('tun1')
        assert ok
        assert 'srv1' not in manager._transport_dead_final
        assert 'srv1' not in manager._transport_step
        assert 'srv1' not in manager._port_dead
        assert stops == ['srv1']
        # the direct stop already ran — reconcile must not stop again
        assert 'srv1' not in manager._transport_restart

    def test_fresh_start_on_dead_server_resets(self, manager, monkeypatch):
        """A stopped->started tunnel joins a latched server — it must
        reset, or the row renders Unreachable instantly."""
        manager.controller.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        manager._transport_dead_final.add('srv1')
        manager._transport_step['srv1'] = 2
        monkeypatch.setattr(manager, '_stop_frpc', lambda sid, path: True)
        monkeypatch.setattr(manager, '_reload_daemon', lambda sid, path: True)
        ok, _ = manager.start_tunnel('tun1')
        assert ok
        assert 'srv1' not in manager._transport_dead_final
        assert 'srv1' not in manager._transport_step

    def test_fresh_start_on_healthy_server_no_reset(self, manager, monkeypatch):
        """Not latched -> hot reload only; no frpc bounce."""
        manager.controller.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        stops = []
        monkeypatch.setattr(manager, '_stop_frpc',
                            lambda sid, path: stops.append(sid) or True)
        monkeypatch.setattr(manager, '_reload_daemon', lambda sid, path: True)
        ok, _ = manager.start_tunnel('tun1')
        assert ok
        assert 'srv1' not in manager._transport_restart
        assert stops == []

    def test_remove_config_clears_all_server_state(self, manager):
        """A re-added server must not inherit stale failure state."""
        manager._transport_dead_final.add('srv1')
        manager._unreachable_reason['srv1'] = 'dead'
        manager._transport_step['srv1'] = 2
        manager._transport_dead_since['srv1'] = time.time()
        manager._transport_restart.add('srv1')
        manager._api_down_since['srv1'] = time.time()
        manager._respawning['srv1'] = time.time()
        manager._port_dead['srv1'] = True
        manager._admin_creds['srv1'] = 'pw'
        manager._remove_frpc_config('srv1')
        assert 'srv1' not in manager._transport_dead_final
        assert 'srv1' not in manager._unreachable_reason
        assert 'srv1' not in manager._transport_step
        assert 'srv1' not in manager._transport_dead_since
        assert 'srv1' not in manager._transport_restart
        assert 'srv1' not in manager._api_down_since
        assert 'srv1' not in manager._respawning
        assert 'srv1' not in manager._port_dead
        assert 'srv1' not in manager._admin_creds


class TestStatusRendering:
    def _desired(self, manager):
        manager.controller.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        manager.desired_tunnels.add('tun1')
        manager.frp_daemons['srv1'] = {'api_up': True, 'admin_port': 7400}

    def test_restart_pending_renders_restarting(self, manager):
        """Flag set but restart not landed -> 'frpc restarting', not the
        next transport's name."""
        self._desired(manager)
        manager._transport_restart.add('srv1')
        st = manager.get_tunnel_statuses()
        assert st['tun1']['short'] == 'frpc restarting…'

    def test_dead_final_renders_unreachable(self, manager):
        self._desired(manager)
        manager._transport_dead_final.add('srv1')
        manager._unreachable_reason['srv1'] = 'port dead'
        st = manager.get_tunnel_statuses()
        assert st['tun1']['status'] == 'error'
        assert st['tun1']['short'] == 'Unreachable :7000'
        assert st['tun1']['message'] == 'port dead'

    def test_countdown_uses_fast_window_when_port_dead(self, manager):
        """The render must count down from the window the health check
        will actually apply — 5s fast-dead, not the 30s fallback."""
        self._desired(manager)
        manager._transport_dead_since['srv1'] = time.time() - 1
 


class TestNativeHealthCheck:
    """frpc's native [proxies.healthCheck] — marks 'check failed' when the
    local service stops listening and releases the remote port."""

    def _proxies(self, manager, tunnel):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': tunnel}
        manager.desired_tunnels.add('tun1')
        content = manager._build_frpc_config('srv1', '10.0.0.1', 'tok')
        return {p['name']: p for p in tomllib.loads(content)['proxies']}

    def test_main_proxy_has_healthcheck(self, manager):
        main = self._proxies(manager, make_tunnel())['tun1']
        assert main['healthCheck']['type'] == 'tcp'
        assert main['healthCheck']['intervalSeconds'] == 5

    def test_udp_proxies_skip_healthcheck(self, manager):
        by_name = self._proxies(manager, make_tunnel(
            extra_ports='udp:7881:localhost:7881, raw:7882:localhost:7882'))
        assert 'healthCheck' in by_name['tun1-x7882']       # raw -> tcp probe
        assert 'healthCheck' not in by_name['tun1-x7881']   # udp -> skipped

    def test_tcp_range_checked_udp_range_skipped(self, manager):
        by_name = self._proxies(manager, make_tunnel(
            extra_ports='tcp:6000-6002:localhost:7000-7002,'
                        'udp:50000-50020:localhost:50000-50020'))
        assert 'healthCheck' in by_name['range:tun1-x6000']
        assert 'healthCheck' not in by_name['range:tun1-x50000']

    def test_check_failed_maps_to_warning(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        manager.start_tunnel('tun1')
        manager.frp_daemons['srv1']['api_up'] = True
        manager.proxy_statuses = {'tun1': {'name': 'tun1', 'status': 'check failed'}}
        status = manager.get_tunnel_statuses()['tun1']
        assert status['status'] == 'warning'
        assert 'not listening' in status['message']

    def test_proxy_error_still_error(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': make_tunnel()}
        manager.start_tunnel('tun1')
        manager.frp_daemons['srv1']['api_up'] = True
        manager.proxy_statuses = {'tun1': {'name': 'tun1', 'status': 'error',
                                           'err': 'dial fail'}}
        assert manager.get_tunnel_statuses()['tun1']['status'] == 'error'


class TestRouteHealthAndStats:
    """E2E HTTPS probe through the public hostname -> route_health/edge status."""

    def _start(self, manager, tunnel=None):
        c = manager.controller
        c.objects = {'srv1': make_server(), 'tun1': tunnel or make_tunnel()}
        manager.start_tunnel('tun1')
        manager.frp_daemons['srv1']['api_up'] = True
        manager.proxy_statuses = {'tun1': {'name': 'tun1', 'status': 'running'}}

    def _head(self, monkeypatch, code):
        import controllers.tunnel_manager as tm_mod

        class Resp:
            status_code = code
        monkeypatch.setattr(tm_mod.requests, 'head', lambda *a, **k: Resp())

    def test_latency_in_running_message(self, manager, monkeypatch):
        self._head(monkeypatch, 200)
        self._start(manager)
        manager._check_route_health()
        status = manager.get_tunnel_statuses()['tun1']
        assert status['status'] == 'running'
        assert 'ms' in status['message']

    def test_502_marks_edge_status(self, manager, monkeypatch):
        self._head(monkeypatch, 502)
        self._start(manager)
        manager._check_route_health()
        status = manager.get_tunnel_statuses()['tun1']
        assert status['status'] == 'edge'
        assert '502' in status['message']

    def test_unreachable_marks_edge_status(self, manager, monkeypatch):
        import controllers.tunnel_manager as tm_mod

        def boom(*a, **k):
            raise tm_mod.requests.ConnectionError('refused')
        monkeypatch.setattr(tm_mod.requests, 'head', boom)
        self._start(manager)
        manager._check_route_health()
        status = manager.get_tunnel_statuses()['tun1']
        assert status['status'] == 'edge'
        assert 'unreachable' in status['message']

    def test_401_counts_healthy(self, manager, monkeypatch):
        """An auth-gated route still proves the whole path is alive."""
        self._head(monkeypatch, 401)
        self._start(manager)
        manager._check_route_health()
        assert manager.get_tunnel_statuses()['tun1']['status'] == 'running'

    def test_wildcard_hostname_skipped(self, manager, monkeypatch):
        import controllers.tunnel_manager as tm_mod

        def boom(*a, **k):
            raise AssertionError('wildcard route must not be probed')
        monkeypatch.setattr(tm_mod.requests, 'head', boom)
        self._start(manager, make_tunnel(hostname='*.lab.example.com'))
        manager._check_route_health()
        assert manager.route_health == {}

    def test_drop_count_in_running_message(self, manager, monkeypatch):
        self._head(monkeypatch, 200)
        self._start(manager)
        manager.tunnel_stats['tun1'] = {'drops': 3, 'last_drop': time.time()}
        manager._check_route_health()
        assert '3 drops' in manager.get_tunnel_statuses()['tun1']['message']


class TestUnprovisionedGate:
    def test_start_refuses_unprovisioned_server(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(provisioned=False), 'tun1': make_tunnel()}
        ok, msg = manager.start_tunnel('tun1')
        assert not ok
        assert 'not been provisioned' in msg

    def test_local_route_allowed_unprovisioned(self, manager):
        c = manager.controller
        c.objects = {'srv1': make_server(provisioned=False),
                     'tun1': make_tunnel(route_type='local')}
        ok, msg = manager.start_tunnel('tun1')
        assert ok, msg


class TestDesiredStateSharing:
    """GUI + `nn` share desired.json — each process's reconcile must merge
    with on-disk state instead of clobbering the other's tunnels."""

    def _second(self, controller, tmp_path):
        from controllers.tunnel_manager import TunnelManager
        return TunnelManager(
            controller,
            frp_config_dir=str(tmp_path),
            ensure_daemon=lambda: True,
            frpc_command=[sys.executable, FAKE_FRPC],
            start_monitor=False)

    def _objects(self):
        return {'srv1': make_server(),
                'tun1': make_tunnel(),
                'tun2': make_tunnel(tid='tun2', remote_port='8444',
                                    hostname='b.example.com')}

    def test_other_process_start_survives_reconcile(self, manager, tmp_path):
        c = manager.controller
        c.objects = self._objects()
        manager.start_tunnel('tun1')          # GUI: disk={tun1}

        cli_tm = self._second(c, tmp_path)    # CLI instance recovers {tun1}
        ok, _ = cli_tm.start_tunnel('tun2')   # disk={tun1,tun2}
        assert ok

        # GUI reconcile (e.g. its monitor or another start/stop) must not
        # delete the CLI-started tunnel's proxy.
        manager._reconcile()
        text = _toml_text(manager)
        assert 'tun2' in text
        desired = json.load(open(manager._desired_state_path()))
        assert set(desired['tunnels']) == {'tun1', 'tun2'}

    def test_stop_in_other_process_wins(self, manager, tmp_path):
        c = manager.controller
        c.objects = self._objects()
        manager.start_tunnel('tun1')
        manager.start_tunnel('tun2')

        cli_tm = self._second(c, tmp_path)
        cli_tm.stop_tunnel('tun1')            # CLI: disk={tun2}

        manager._reconcile()
        desired = json.load(open(manager._desired_state_path()))
        assert 'tun1' not in desired['tunnels']
        assert 'tun1' not in _toml_text(manager)

    def test_fresh_instance_recovers_shared_state(self, manager, tmp_path):
        c = manager.controller
        c.objects = self._objects()
        manager.start_tunnel('tun1')
        manager.start_tunnel('tun2')

        cli_tm = self._second(c, tmp_path)
        assert cli_tm.desired_tunnels == {'tun1', 'tun2'}

    def test_deleted_tunnel_stays_out(self, manager, tmp_path):
        c = manager.controller
        c.objects = self._objects()
        manager.start_tunnel('tun1')
        del c.objects['tun1']                  # object deleted from store
        cli_tm = self._second(c, tmp_path)     # still sees stale desired entry
        cli_tm._reconcile()                    # prunes it
        assert 'tun1' not in cli_tm.desired_tunnels
