import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from backend import vpn_proxy_routing as vpr


class VpnProxyRoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = os.path.join(self.tmp.name, "vpn.json")
        self._patch = patch.object(vpr, "_CONFIG_PATH", self.cfg)
        self._patch.start()
        vpr._cache.update(mtime=None, enabled=False, domains={})

    def tearDown(self):
        self._patch.stop()
        vpr._cache.update(mtime=None, enabled=False, domains={})
        self.tmp.cleanup()

    def _write(self, enabled):
        with open(self.cfg, "w") as fh:
            json.dump({"enabled": enabled, "domains": {"taipeitimes.com": "http://127.0.0.1:8891"}}, fh)
        # force an mtime change even on coarse filesystems
        os.utime(self.cfg, (os.stat(self.cfg).st_atime, os.stat(self.cfg).st_mtime + len(str(enabled))))

    def test_disabled_routes_nothing(self):
        self._write(False)
        self.assertIsNone(vpr.get_vpn_proxies("https://www.taipeitimes.com/"))

    def test_enabled_matches_host_www_and_subdomain_only(self):
        self._write(True)
        want = {"http": "http://127.0.0.1:8891", "https": "http://127.0.0.1:8891"}
        self.assertEqual(vpr.get_vpn_proxies("https://www.taipeitimes.com/news"), want)
        self.assertEqual(vpr.get_vpn_proxies("https://taipeitimes.com"), want)
        self.assertEqual(vpr.get_vpn_proxies("https://m.taipeitimes.com/x"), want)
        self.assertIsNone(vpr.get_vpn_proxies("https://nottaipeitimes.com/"))
        self.assertIsNone(vpr.get_vpn_proxies("https://example.org/"))

    def test_missing_config_is_safe(self):
        self.assertIsNone(vpr.get_vpn_proxies("https://www.taipeitimes.com/"))

    def test_transport_passes_proxy_from_first_request(self):
        self._write(True)
        from backend.adapters import transport

        captured = {}
        fake = MagicMock(status_code=200, text="ok", headers={})

        def fake_get(url, **kw):
            captured["proxies"] = kw.get("proxies")
            return fake

        with patch.object(transport, "CURL_CFFI_AVAILABLE", True), \
             patch.object(transport._cffi_requests, "get", side_effect=fake_get):
            transport._do_get("https://www.taipeitimes.com/news", None, {}, 10)
        self.assertEqual(captured["proxies"], {"http": "http://127.0.0.1:8891", "https": "http://127.0.0.1:8891"})

    def test_shipped_config_is_off_and_lists_both_sites(self):
        self._patch.stop()
        try:
            real = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "vpn_proxy_routed_domains.json")
            data = json.load(open(real))
            self.assertFalse(data["enabled"], "must ship disabled until the containers are verified")
            self.assertEqual(set(data["domains"]), {"taipeitimes.com", "energymin.gov.lk"})
        finally:
            self._patch.start()


if __name__ == "__main__":
    unittest.main()
