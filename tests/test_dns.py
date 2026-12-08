"""Unit tests for the opt-in Cloudflare DNS sync (utils/dns.py)."""
import sys
import os
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from utils.dns import CloudflareClient, sync_tunnel_dns
import utils.dns as dns_mod


def _client(zones=None, records=None, post_result=None):
    client = CloudflareClient('tok', session=MagicMock())
    zones = zones if zones is not None else [{'id': 'z1', 'name': 'example.com'}]
    client._get = MagicMock(side_effect=lambda path, **p:
                            {'result': zones} if path == '/zones'
                            else {'result': records or []})
    client._post = MagicMock(return_value=post_result or {'success': True})
    return client


class TestFindZoneId:
    def test_exact_match(self):
        assert _client()._find_zone_id('example.com') == 'z1'

    def test_subdomain_longest_suffix(self):
        zones = [{'id': 'z1', 'name': 'example.com'},
                 {'id': 'z2', 'name': 'lab.example.com'}]
        assert _client(zones=zones)._find_zone_id('a.lab.example.com') == 'z2'

    def test_wildcard_stripped(self):
        assert _client()._find_zone_id('*.example.com') == 'z1'

    def test_no_zone_returns_none(self):
        assert _client()._find_zone_id('other.org') is None


class TestEnsureARecord:
    def test_creates_when_missing(self):
        client = _client()
        ok, msg = client.ensure_a_record('app.example.com', '1.2.3.4')
        assert ok
        client._post.assert_called_once()
        payload = client._post.call_args[0][1]
        assert payload['type'] == 'A'
        assert payload['name'] == 'app.example.com'
        assert payload['content'] == '1.2.3.4'
        assert payload['proxied'] is False

    def test_existing_matching_record_untouched(self):
        client = _client(records=[{'content': '1.2.3.4'}])
        ok, msg = client.ensure_a_record('app.example.com', '1.2.3.4')
        assert ok
        client._post.assert_not_called()

    def test_existing_other_ip_left_alone(self):
        client = _client(records=[{'content': '9.9.9.9'}])
        ok, msg = client.ensure_a_record('app.example.com', '1.2.3.4')
        assert ok and '9.9.9.9' in msg
        client._post.assert_not_called()

    def test_no_zone_fails(self):
        client = _client(zones=[])
        ok, msg = client.ensure_a_record('app.example.com', '1.2.3.4')
        assert not ok and 'no Cloudflare zone' in msg

    def test_api_rejection_propagates_message(self):
        client = _client(post_result={'success': False,
                                      'errors': [{'message': 'invalid name'}]})
        ok, msg = client.ensure_a_record('app.example.com', '1.2.3.4')
        assert not ok and 'invalid name' in msg


class TestSyncTunnelDns:
    def test_empty_token_noop(self):
        assert sync_tunnel_dns('', ['app.example.com'], '1.2.3.4') == []

    def test_empty_hostnames_noop(self):
        assert sync_tunnel_dns('tok', [], '1.2.3.4') == []

    def test_one_log_line_per_hostname(self, monkeypatch):
        fake = MagicMock()
        fake.ensure_a_record.side_effect = [(True, 'created'), (False, 'boom')]
        monkeypatch.setattr(dns_mod, 'CloudflareClient', lambda t: fake)
        logs = sync_tunnel_dns('tok', ['a.example.com', 'b.example.com'], '1.2.3.4')
        assert len(logs) == 2
        assert logs[0].startswith('✅') and logs[1].startswith('⚠️')

    def test_api_exception_never_raises(self, monkeypatch):
        import requests
        fake = MagicMock()
        fake.ensure_a_record.side_effect = requests.ConnectionError('down')
        monkeypatch.setattr(dns_mod, 'CloudflareClient', lambda t: fake)
        logs = sync_tunnel_dns('tok', ['a.example.com'], '1.2.3.4')
        assert len(logs) == 1 and 'Cloudflare API error' in logs[0]
