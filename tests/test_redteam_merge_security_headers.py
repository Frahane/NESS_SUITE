from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "app.py").read_text(encoding="utf-8")
CONFIG = (ROOT / "config.py").read_text(encoding="utf-8")
ENV = (ROOT / ".env.example").read_text(encoding="utf-8")


class RedTeamMergeSecurityHeaderContracts(unittest.TestCase):
    def test_voip_keeps_a_strict_same_origin_policy(self):
        voip_policy = APP[APP.index('if request.path == "/voip":'):APP.index('else:', APP.index('if request.path == "/voip":'))]
        self.assertIn('"script-src \'self\'; "', voip_policy)
        self.assertIn('"style-src \'self\'; "', voip_policy)
        self.assertIn("connect_sources = [", voip_policy)
        self.assertIn("csp_connect_origins()", voip_policy)
        self.assertIn('f"connect-src {connect_src}; "', voip_policy)
        self.assertNotIn("connect-src *", voip_policy)
        self.assertNotIn("unsafe-inline", voip_policy)
        self.assertNotIn("unsafe-eval", voip_policy)
        self.assertIn("media-src ", voip_policy)
        self.assertIn("worker-src ", voip_policy)
        self.assertIn('"object-src \'none\'; "', voip_policy)

    def test_camera_permission_is_denied_by_default_and_allowed_only_on_voip(self):
        self.assertIn('camera_policy = "(self)" if request.path in ("/voip", "/voip/") else "()"', APP)
        self.assertIn('f"camera={camera_policy}, microphone=(self), geolocation=()"', APP)
        self.assertIn('Camera is denied by default and enabled only on the explicit NESS Voice', APP)

    def test_hsts_requires_direct_https_or_an_explicitly_trusted_proxy(self):
        self.assertIn('if hsts and _request_is_https():', APP)
        self.assertIn('if peer in TRUSTED_PROXIES:', APP)
        self.assertIn('proto == "https"', APP)
        self.assertIn('HSTS_ENABLED = _env_bool("HSTS_ENABLED", True)', CONFIG)
        self.assertIn('HSTS_PRELOAD = _env_bool("HSTS_PRELOAD", False)', CONFIG)

    def test_subdomain_hsts_is_opt_in_not_a_silent_domain_wide_commitment(self):
        self.assertIn('HSTS_INCLUDE_SUBDOMAINS = _env_bool("HSTS_INCLUDE_SUBDOMAINS", False)', CONFIG)
        self.assertIn('HSTS_INCLUDE_SUBDOMAINS=0', ENV)
        self.assertIn('Enable includeSubDomains only after confirming every subdomain is HTTPS-only.', ENV)

    def test_public_metadata_never_uses_an_arbitrary_remote_host_as_its_origin(self):
        self.assertIn('configured = _validated_public_origin(_PBU) if _PBU else ""', APP)
        origin_fn = APP[APP.index('def _validated_public_origin'):APP.index('def public_base_url(')]
        public_fn = APP[APP.index('def public_base_url()'):APP.index('def build_og_meta(')]
        self.assertIn('parsed.scheme.lower() == "http" and not loopback', origin_fn)
        self.assertIn('peer not in _TRUSTED or not _request_is_https()', public_fn)
        self.assertIn('X-Forwarded-Host', public_fn)
        self.assertIn('PUBLIC_BASE_URL=', ENV)


if __name__ == "__main__":
    unittest.main()
