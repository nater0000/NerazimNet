"""Unit tests for ServerProvisioner — arch detection and extra_ports parsing."""
import time

import pytest
from paramiko.ssh_exception import AuthenticationException

from controllers.server_provisioner import ServerProvisioner


class FakeResult:
    def __init__(self, ok=True, stdout='', stderr=''):
        self.ok = ok
        self.stdout = stdout
        self.stderr = stderr


class FakeConnection:
    """Records run/sudo commands; answers 'uname -m' with a canned arch."""

    def __init__(self, machine='x86_64', certbot_certificates='',
                 ss_tcp='tcp LISTEN 0 4096 0.0.0.0:7000',
                 ss_udp='udp UNCONN 0 0 0.0.0.0:7000',
                 sites_enabled=None):
        self.machine = machine
        self.certbot_certificates = certbot_certificates
        self.ss_tcp = ss_tcp
        self.ss_udp = ss_udp
        self.sites_enabled = sites_enabled or {}  # filename -> conf content
        self.commands = []
        self.uploads = {}  # remote_path -> content

    def run(self, cmd, **kwargs):
        self.commands.append(cmd)
        if cmd == 'uname -m':
            return FakeResult(stdout=f'{self.machine}\n')
        if '--version' in cmd:
            return FakeResult(ok=False)  # force install path
        if 'ss -tln' in cmd:
            return FakeResult(stdout=self.ss_tcp)
        if 'ss -uln' in cmd:
            return FakeResult(stdout=self.ss_udp)
        if 'ls -1 /etc/nginx/sites-enabled/' in cmd:
            return FakeResult(
                stdout="".join(f"{n}\n" for n in self.sites_enabled))
        if cmd.startswith('cat '):
            for fname, content in self.sites_enabled.items():
                if f"/etc/nginx/sites-enabled/{fname}" in cmd:
                    return FakeResult(stdout=content)
        return FakeResult()

    def sudo(self, cmd, **kwargs):
        self.commands.append(cmd)
        if cmd.startswith('certbot certificates'):
            # Route sync's cert check pipes through grep; the wildcard
            # lineage lookup doesn't. Answer each shape separately.
            if 'grep' in cmd:
                return FakeResult(ok=True)  # "certificate already exists"
            return FakeResult(stdout=self.certbot_certificates)
        if 'cert-name' in cmd:
            # Emulate the wrapper: lineage name covering the hostname,
            # parsed from certbot_certificates.
            host = cmd.rsplit("'", 2)[-2] if "'" in cmd else ''
            cert_name = None
            for line in self.certbot_certificates.splitlines():
                line = line.strip()
                if line.startswith('Certificate Name:'):
                    cert_name = line.split(':', 1)[1].strip()
                elif line.startswith('Domains:') and cert_name:
                    if host in line.split(':', 1)[1].split():
                        return FakeResult(stdout=cert_name + '\n')
            return FakeResult(stdout='')
        return FakeResult()

    def put(self, file_obj, remote=None):
        self.uploads[remote] = file_obj.read().decode('utf-8')
        return FakeResult()


@pytest.fixture
def provisioner():
    return ServerProvisioner(host='10.0.0.1', admin_user='admin', frp_version='v0.71.0')


class TestInstallFrpsArch:
    def test_x86_64_downloads_amd64(self, provisioner):
        conn = FakeConnection('x86_64')
        assert provisioner._install_frps(conn)
        curl = next(cmd for cmd in conn.commands if 'curl' in cmd)
        assert 'frp_0.71.0_linux_amd64.tar.gz' in curl

    @pytest.mark.parametrize('machine', ['aarch64', 'arm64'])
    def test_arm_downloads_arm64(self, provisioner, machine):
        conn = FakeConnection(machine)
        assert provisioner._install_frps(conn)
        curl = next(cmd for cmd in conn.commands if 'curl' in cmd)
        assert 'frp_0.71.0_linux_arm64.tar.gz' in curl

    def test_unsupported_arch_fails_before_download(self, provisioner):
        conn = FakeConnection('riscv64')
        assert not provisioner._install_frps(conn)
        assert not any('curl' in cmd for cmd in conn.commands)
        assert any('riscv64' in msg for msg in provisioner.log_output)


class TestParseExtraPorts:
    def test_single_ports(self, provisioner):
        http, stream = provisioner._parse_extra_ports(
            '7880:localhost:7880, udp:7881:localhost:7881, raw:7882:localhost:7882')
        assert http == [7880]
        assert {'port': 7881, 'udp': True, 'range': False} in stream
        assert {'port': 7882, 'udp': False, 'range': False} in stream

    def test_udp_range(self, provisioner):
        http, stream = provisioner._parse_extra_ports(
            'udp:50000-50020:localhost:50000-50020')
        assert http == []
        assert stream == [{'port': '50000-50020', 'udp': True, 'range': True}]

    def test_http_range_rejected(self, provisioner):
        http, stream = provisioner._parse_extra_ports('8000-8010:localhost:8000-8010')
        assert http == [] and stream == []
        assert any('ranges' in msg for msg in provisioner.log_output)

    def test_invalid_spec_skipped(self, provisioner):
        http, stream = provisioner._parse_extra_ports('not-a-port')
        assert http == [] and stream == []


class TestNginxStreamTemplate:
    def test_range_expands_to_per_port_blocks(self, provisioner):
        """Nginx has no `listen` range syntax — ranges render one block per port."""
        template = provisioner.jinja_env.get_template('nginx_stream.conf.j2')
        content = template.render(
            stream_ports=[{'port': 50000, 'udp': True},
                          {'port': 50001, 'udp': True}],
            server_ip='')
        assert 'listen 50000 udp;' in content
        assert 'listen 50001 udp;' in content
        assert 'proxy_pass 127.0.0.1:50000;' in content
        assert 'proxy_pass 127.0.0.1:50001;' in content

    def test_single_port_unchanged(self, provisioner):
        template = provisioner.jinja_env.get_template('nginx_stream.conf.j2')
        content = template.render(
            stream_ports=[{'port': 7881, 'udp': True}],
            server_ip='')
        assert 'listen 7881 udp;' in content
        assert 'proxy_pass 127.0.0.1:7881;' in content


def _render_site(provisioner, **overrides):
    params = dict(hostname='app.example.com', remote_port=8443,
                  http_extra_ports=[], server_ip='1.2.3.4',
                  ssl_enabled=True, cert_name='app.example.com',
                  max_body_size='', proxy_timeout='',
                  allowed_ips=None, auth_file=None)
    params.update(overrides)
    return provisioner.jinja_env.get_template('nginx_site.conf.j2').render(**params)


class TestNginxSiteTemplate:
    def test_defaults_match_previous_behavior(self, provisioner):
        content = _render_site(provisioner)
        assert 'client_max_body_size' not in content
        assert 'auth_basic' not in content
        assert 'deny all' not in content
        assert 'listen 443 ssl;' in content
        assert 'return 301 https://' in content
        assert '/etc/letsencrypt/live/app.example.com/' in content

    def test_max_body_size_and_timeout(self, provisioner):
        content = _render_site(provisioner, max_body_size='100m', proxy_timeout='300')
        assert 'client_max_body_size 100m;' in content
        assert 'proxy_read_timeout 300s;' in content

    def test_access_controls_render(self, provisioner):
        content = _render_site(provisioner,
                               allowed_ips=['1.2.3.4', '10.0.0.0/8'],
                               auth_file='/etc/nginx/htpasswd-app.example.com')
        assert 'allow 1.2.3.4;' in content
        assert 'allow 10.0.0.0/8;' in content
        assert 'deny all;' in content
        assert 'auth_basic "Restricted";' in content
        assert 'auth_basic_user_file /etc/nginx/htpasswd-app.example.com;' in content

    def test_http_only_when_no_cert(self, provisioner):
        content = _render_site(provisioner, hostname='*.lab.example.com',
                               ssl_enabled=False)
        assert 'listen 443 ssl' not in content
        assert 'return 301' not in content
        assert 'ssl_certificate' not in content
        assert 'proxy_pass http://127.0.0.1:8443;' in content

    def test_wildcard_cert_name_override(self, provisioner):
        content = _render_site(provisioner, hostname='*.lab.example.com',
                               cert_name='lab.example.com')
        assert 'server_name *.lab.example.com;' in content
        assert '/etc/letsencrypt/live/lab.example.com/' in content


class TestParseAllowedIps:
    def test_valid_entries_normalized(self, provisioner):
        valid, rejected = provisioner._parse_allowed_ips('1.2.3.4, 10.0.0.0/8, ::1')
        assert valid == ['1.2.3.4', '10.0.0.0/8', '::1']
        assert rejected == []

    def test_invalid_entries_skipped(self, provisioner):
        valid, rejected = provisioner._parse_allowed_ips('1.2.3.4, not-an-ip, 999.1.1.1')
        assert valid == ['1.2.3.4']
        assert rejected == ['not-an-ip', '999.1.1.1']

    def test_empty_returns_none(self, provisioner):
        assert provisioner._parse_allowed_ips('') == ([], [])
        assert provisioner._parse_allowed_ips(' , ') == ([], [])


class TestWildcardCertDiscovery:
    CERTS = """  Certificate Name: lab.example.com
    Domains: *.lab.example.com
  Certificate Name: app.example.com
    Domains: app.example.com
"""

    def test_finds_covering_cert(self, provisioner):
        conn = FakeConnection(certbot_certificates=self.CERTS)
        assert provisioner._find_wildcard_cert(conn, '*.lab.example.com') == 'lab.example.com'

    def test_no_match_returns_none(self, provisioner):
        conn = FakeConnection(certbot_certificates=self.CERTS)
        assert provisioner._find_wildcard_cert(conn, '*.other.com') is None


class TestSyncSingleRoute:
    def _tunnel(self, **kw):
        t = {'hostname': 'app.example.com', 'remote_port': '8443',
             'extra_ports': ''}
        t.update(kw)
        return t

    def test_wildcard_without_cert_serves_http_only(self, provisioner):
        conn = FakeConnection()  # certbot certificates -> empty
        assert provisioner._sync_single_route(conn, self._tunnel(hostname='*.lab.example.com'), '1.2.3.4')
        site = next(v for k, v in conn.uploads.items() if 'wildcard.lab.example.com' in k)
        assert 'listen 443' not in site
        assert 'proxy_pass http://127.0.0.1:8443;' in site
        assert any('wildcard' in m.lower() for m in provisioner.log_output)

    def test_basic_auth_uploads_htpasswd(self, provisioner):
        conn = FakeConnection()
        tunnel = self._tunnel(auth_user='admin', auth_password='s3cret')
        assert provisioner._sync_single_route(conn, tunnel, '1.2.3.4')
        ht = next(v for k, v in conn.uploads.items() if 'htpasswd' in k)
        assert ht.startswith('admin:$apr1$')
        site = next(v for v in conn.uploads.values() if 'server_name app.example.com' in v)
        assert 'auth_basic_user_file /etc/nginx/htpasswd-app.example.com;' in site

    def test_conf_name_sanitizes_wildcard(self, provisioner):
        assert provisioner._conf_name('*.lab.example.com') == 'wildcard.lab.example.com'
        assert provisioner._conf_name('app.example.com') == 'app.example.com'


class TestVerifyFrpsEndpoint:
    def test_fails_when_not_listening(self, provisioner):
        conn = FakeConnection(ss_tcp='', ss_udp='')
        assert not provisioner._verify_frps_endpoint(conn)
        assert any('not listening' in m for m in provisioner.log_output)

    def test_warns_when_externally_unreachable(self, provisioner, monkeypatch):
        import controllers.server_provisioner as sp_mod
        def boom(addr, timeout=None):
            raise OSError('timed out')
        monkeypatch.setattr(sp_mod.socket, 'create_connection', boom)
        conn = FakeConnection()
        # Verification itself doesn't fail provisioning — the listener is
        # confirmed; the loud warning tells the user to fix the provider fw.
        assert provisioner._verify_frps_endpoint(conn)
        assert any('provider' in m.lower() and 'firewall' in m.lower()
                   for m in provisioner.log_output)

    def test_passes_fully_reachable(self, provisioner, monkeypatch):
        import controllers.server_provisioner as sp_mod
        class DummySock:
            def __enter__(self): return self
            def __exit__(self, *a): return False
        monkeypatch.setattr(sp_mod.socket, 'create_connection',
                            lambda addr, timeout=None: DummySock())
        assert provisioner._verify_frps_endpoint(FakeConnection())
        assert any('reachable from the internet' in m for m in provisioner.log_output)


class TestStreamTemplateBinding:
    def test_tcp_and_server_ip_binding(self, provisioner):
        template = provisioner.jinja_env.get_template('nginx_stream.conf.j2')
        content = template.render(
            stream_ports=[{'port': 7881, 'udp': False}],
            server_ip='203.0.113.5')
        assert 'listen 203.0.113.5:7881;' in content
        assert ' udp;' not in content


class TestValidatePrincipal:
    def test_valid_usernames(self, provisioner):
        for name in ('root', 'ubuntu', 'deploy-user', 'a_b', 'admin$'):
            provisioner.admin_user = name
            assert provisioner._validate_principal(), name

    def test_injection_rejected(self, provisioner):
        for bad in ('root; rm -rf /', 'root\nALL ALL=(ALL) NOPASSWD: ALL',
                    'root ALL', '-x', '', None):
            provisioner.admin_user = bad
            assert not provisioner._validate_principal(), bad


class CapturingConnection(FakeConnection):
    """FakeConnection that records c.put() payloads and models certbot state:
    has-cert fails until an 'obtain' command has been issued."""

    def __init__(self):
        super().__init__()
        self.puts = []  # [(remote_path, content)]
        self._cert_obtained = False

    def run(self, cmd, **kwargs):
        self.commands.append(cmd)
        return FakeResult(ok=False)  # nothing is already configured

    def put(self, file_obj, remote):
        self.puts.append((remote, file_obj.read().decode('utf-8')))

    def sudo(self, cmd, **kwargs):
        self.commands.append(cmd)
        if 'obtain' in cmd:
            self._cert_obtained = True
        if 'has-cert' in cmd or 'certificates' in cmd:
            return FakeResult(ok=self._cert_obtained)
        return FakeResult()


class TestEnsureCertificate:
    def test_invalid_email_rejected_before_certbot(self, provisioner):
        conn = CapturingConnection()
        provisioner.certbot_email = 'a@b.c; rm -rf /'
        assert not provisioner._ensure_certificate(conn, 'app.example.com')
        assert not any('obtain' in cmd for cmd in conn.commands)
        assert not any('-m ' in cmd for cmd in conn.commands)

    def test_email_injection_into_wrapper_only(self, provisioner):
        """With a valid email the call goes through the wrapper."""
        conn = CapturingConnection()
        provisioner.certbot_email = 'user@example.com'
        assert provisioner._ensure_certificate(conn, 'app.example.com')
        assert any('nerazimnet-certbot obtain app.example.com user@example.com'
                   in cmd for cmd in conn.commands)


class TestSudoersScoping:
    def test_sudoers_has_no_unbounded_grants(self, provisioner):
        conn = CapturingConnection()
        provisioner.admin_user = 'admin'
        assert provisioner._grant_sudo_permissions(conn)
        sudoers = next(content for remote, content in conn.puts
                       if 'NOPASSWD' in content)
        assert 'admin ALL=(ALL) NOPASSWD:' in sudoers
        assert 'nerazimnet-certbot' in sudoers
        assert '/usr/bin/certbot' not in sudoers
        assert 'kill' not in sudoers
        assert 'lsof' not in sudoers
        assert '/etc/nginx/*' not in sudoers  # cp/chmod confined to managed paths


class TestUploadConfigStaging:
    def test_stage_path_is_randomized(self, provisioner):
        conn = CapturingConnection()
        provisioner._upload_config(conn, 'data', '/etc/nginx/x.conf')
        cp_cmds = [c for c in conn.commands if c.startswith('cp /tmp/nerazimnet-')]
        assert cp_cmds
        stage = cp_cmds[0].split()[1]
        assert stage != '/tmp/nerazimnet-x.conf'
        assert stage.startswith('/tmp/nerazimnet-x.conf.')


class TestForeignRouteDiscovery:
    def test_foreign_conf_is_discovered(self, provisioner):
        conn = FakeConnection(sites_enabled={
            'app.example.com': ('server { listen 443 ssl; '
                                'server_name app.example.com; '
                                'proxy_pass http://127.0.0.1:8443; }'),
            'voice-1.i.rickey.io': ('server { listen 443 ssl; '
                                    'server_name voice-1.i.rickey.io; '
                                    'proxy_pass http://127.0.0.1:9090; }'),
            'nrz_zone_abc123': 'limit_req_zone $binary_remote_addr zone=x:1m;',
        })
        found = provisioner._discover_foreign_routes(
            conn, {'app.example.com'}, {'app.example.com'})
        assert len(found) == 1
        assert found[0]['names'] == ['voice-1.i.rickey.io']
        assert found[0]['target'] == 'http://127.0.0.1:9090'
        assert found[0]['file'] == 'voice-1.i.rickey.io'
        assert found[0]['conflict'] == []

    def test_server_name_collision_is_flagged(self, provisioner):
        conn = FakeConnection(sites_enabled={
            'foreign.conf': 'server { server_name app.example.com; }',
        })
        found = provisioner._discover_foreign_routes(
            conn, {'app.example.com'}, {'app.example.com'})
        assert found[0]['conflict'] == ['app.example.com']

    def test_confs_without_server_name_skipped(self, provisioner):
        conn = FakeConnection(sites_enabled={
            'default': 'server { listen 80 default_server; }',
        })
        assert provisioner._discover_foreign_routes(conn, set(), set()) == []

    def test_empty_sites_dir(self, provisioner):
        conn = FakeConnection()
        assert provisioner._discover_foreign_routes(conn, set(), set()) == []


def _render_site(provisioner, **overrides):
    """Render nginx_site.conf.j2 with all params defaulted; tests override."""
    params = dict(hostname='app.example.com', remote_port=8443,
                  http_extra_ports=[], server_ip='1.2.3.4',
                  allowed_ips=None, rate_zone='', ipv6=True,
                  ssl_enabled=True, cert_name='app.example.com',
                  max_body_size='', proxy_timeout='', auth_file=None)
    params.update(overrides)
    return provisioner.jinja_env.get_template('nginx_site.conf.j2').render(**params)


class TestNginxSiteTemplate:
    def test_defaults_emit_no_extras(self, provisioner):
        content = _render_site(provisioner)
        assert 'client_max_body_size' not in content
        assert 'auth_basic' not in content
        assert 'deny all' not in content
        assert 'listen 443 ssl;' in content
        assert 'return 301 https://' in content
        assert '/etc/letsencrypt/live/app.example.com/' in content

    def test_max_body_and_timeout_render(self, provisioner):
        content = _render_site(provisioner, max_body_size='100m',
                               proxy_timeout='300')
        assert 'client_max_body_size 100m;' in content
        assert 'proxy_read_timeout 300s;' in content

    def test_access_controls(self, provisioner):
        content = _render_site(provisioner, allowed_ips=['1.2.3.4'],
                               auth_file='/etc/nginx/htpasswd-app.example.com')
        assert 'allow 1.2.3.4;' in content
        assert 'deny all;' in content
        assert 'auth_basic "Restricted";' in content
        assert 'auth_basic_user_file /etc/nginx/htpasswd-app.example.com;' in content

    def test_http_only_when_ssl_disabled(self, provisioner):
        content = _render_site(provisioner, ssl_enabled=False)
        assert 'listen 443 ssl;' not in content
        assert 'return 301 https://' not in content
        assert 'listen 80;' in content
        assert 'proxy_pass http://127.0.0.1:8443;' in content

    def test_cert_name_override(self, provisioner):
        content = _render_site(provisioner, hostname='*.lab.example.com',
                               cert_name='lab.example.com')
        assert '/etc/letsencrypt/live/lab.example.com/fullchain.pem' in content
        assert 'server_name *.lab.example.com;' in content

    def test_ipv6_disabled_by_param(self, provisioner):
        content = _render_site(provisioner, ipv6=False)
        assert 'listen [::]:443 ssl;' not in content


class TestParseAllowedIps:
    def test_valid_ips(self, provisioner):
        valid, rejected = provisioner._parse_allowed_ips('1.2.3.4, 10.0.0.0/8')
        assert valid == ['1.2.3.4', '10.0.0.0/8']
        assert rejected == []

    def test_invalid_rejected(self, provisioner):
        valid, rejected = provisioner._parse_allowed_ips('not-an-ip, 1.2.3.4')
        assert valid == ['1.2.3.4']
        assert rejected == ['not-an-ip']


class TestWildcardCertDiscovery:
    def test_finds_covering_cert_lineage(self, provisioner):
        certs = (
            "  Certificate Name: lab.example.com\n"
            "    Domains: lab.example.com *.lab.example.com\n"
            "  Certificate Name: other.com\n"
            "    Domains: other.com\n"
        )
        conn = FakeConnection(certbot_certificates=certs)
        assert provisioner._find_wildcard_cert(conn, '*.lab.example.com') == 'lab.example.com'

    def test_no_match_returns_none(self, provisioner):
        certs = "  Certificate Name: app.example.com\n    Domains: app.example.com\n"
        conn = FakeConnection(certbot_certificates=certs)
        assert provisioner._find_wildcard_cert(conn, '*.lab.example.com') is None


class TestConfName:
    def test_wildcard_sanitized(self, provisioner):
        assert provisioner._conf_name('*.lab.example.com') == 'wildcard.lab.example.com'

    def test_plain_hostname_unchanged(self, provisioner):
        assert provisioner._conf_name('app.example.com') == 'app.example.com'


class TestSyncSingleRoute:
    def _route(self, **kw):
        route = {'hostname': 'app.example.com', 'remote_port': 8443,
                 'route_type': 'tunnel'}
        route.update(kw)
        return route

    def _find_upload(self, conn, needle):
        """Staged uploads are keyed by random /tmp names — match by content."""
        return next((c for c in conn.uploads.values() if needle in c), None)

    def test_https_route_uploads_site(self, provisioner):
        conn = FakeConnection()
        assert provisioner._sync_single_route(conn, self._route(), server_ip='1.2.3.4')
        site = self._find_upload(conn, 'server_name app.example.com')
        assert site and 'listen 443 ssl;' in site

    def test_wildcard_without_cert_renders_http_only(self, provisioner):
        conn = FakeConnection()  # no certs -> cert-name returns empty
        assert provisioner._sync_single_route(
            conn, self._route(hostname='*.lab.example.com'), server_ip='1.2.3.4')
        site = self._find_upload(conn, 'server_name *.lab.example.com')
        assert site
        assert 'listen 443' not in site
        assert 'proxy_pass http://127.0.0.1:8443;' in site

    def test_basic_auth_uploads_htpasswd(self, provisioner):
        conn = FakeConnection()
        assert provisioner._sync_single_route(
            conn, self._route(auth_user='admin', auth_password='s3cret'),
            server_ip='1.2.3.4')
        ht = self._find_upload(conn, 'admin:$apr1$')
        assert ht
        site = self._find_upload(conn, 'server_name app.example.com')
        assert 'auth_basic_user_file /etc/nginx/htpasswd-app.example.com;' in site

    def test_basic_auth_requires_user_and_password(self, provisioner):
        conn = FakeConnection()
        assert provisioner._sync_single_route(
            conn, self._route(auth_user='admin'), server_ip='1.2.3.4')
        assert self._find_upload(conn, '$apr1$') is None
        site = self._find_upload(conn, 'server_name app.example.com')
        assert 'auth_basic' not in site


class TestVerifyFrpsEndpoint:
    def test_listeners_and_reachability_ok(self, provisioner, monkeypatch):
        conn = FakeConnection()
        monkeypatch.setattr('socket.create_connection', lambda *a, **k: None)
        assert provisioner._verify_frps_endpoint(conn)

    def test_missing_tcp_listener_fails(self, provisioner, monkeypatch):
        conn = FakeConnection(ss_tcp='')
        monkeypatch.setattr('socket.create_connection', lambda *a, **k: None)
        assert not provisioner._verify_frps_endpoint(conn)
        assert any('not listening' in m for m in provisioner.log_output)

    def test_unreachable_warns_but_is_not_fatal(self, provisioner, monkeypatch):
        """Provider-firewall drops can't be fixed from inside the VPS — the
        check logs a loud warning but doesn't fail provisioning."""
        conn = FakeConnection()
        def refuse(*a, **k):
            raise OSError('refused')
        monkeypatch.setattr('socket.create_connection', refuse)
        assert provisioner._verify_frps_endpoint(conn)
        assert any('NOT reachable' in m for m in provisioner.log_output)


class TestOpenWithRetry:
    """Transient banner/transport failures retry; auth errors do not."""

    def _conn(self, failures):
        class C:
            def __init__(self):
                self.calls = 0
            def open(self):
                self.calls += 1
                if self.calls <= failures:
                    raise OSError('Error reading SSH protocol banner')
        return C()

    def test_succeeds_after_transient_failures(self, monkeypatch):
        monkeypatch.setattr(time, 'sleep', lambda s: None)
        conn = self._conn(2)
        ServerProvisioner._open_with_retry(conn)
        assert conn.calls == 3

    def test_gives_up_after_attempts(self, monkeypatch):
        monkeypatch.setattr(time, 'sleep', lambda s: None)
        conn = self._conn(99)
        with pytest.raises(OSError):
            ServerProvisioner._open_with_retry(conn, attempts=3)
        assert conn.calls == 3

    def test_auth_error_not_retried(self, monkeypatch):
        monkeypatch.setattr(time, 'sleep', lambda s: None)
        class C:
            def __init__(self): self.calls = 0
            def open(self):
                self.calls += 1
                raise AuthenticationException('bad key')
        conn = C()
        with pytest.raises(AuthenticationException):
            ServerProvisioner._open_with_retry(conn)
        assert conn.calls == 1
