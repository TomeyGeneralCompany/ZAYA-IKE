"""Verify harvester reads modern React/Vite SPA websites safely."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from enrichment import harvester


class _FakeResponse:
    def __init__(self, text: str, content_type: str = "text/html; charset=utf-8", status_code: int = 200):
        self.text = text
        self.headers = {"content-type": content_type}
        self.status_code = status_code


class HarvesterSpaTests(unittest.TestCase):
    def test_empty_body_react_spa_extracts_meta_and_same_origin_bundle_only(self):
        html = """<!doctype html><html><head>
        <title>Northbay Holdings LLC</title>
        <meta name="description" content="Holding and service company operating retail and repair divisions" />
        <script type="module" src="/assets/index-123.js"></script>
        <script src="https://cdn.thirdparty.example/analytics.js"></script>
        </head><body><div id="root"></div></body></html>"""
        bundle = (
            'const copy = ["General contracting and construction capability covering project coordination and site work.",'
            '"Dedicated online storefronts spanning office, janitorial, furniture, and food service supply.",'
            '"Mechanical work and repair services covering automotive, small engine, and equipment maintenance.",'
            '"hello@northbayholdings.test",'
            '"Failed to notify parent window about API error:",'
            '"flex-col items-center justify-between px-4 py-2 bg-slate-900"];'
        )
        requested_urls = []

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def get(self, url, follow_redirects=True):
                requested_urls.append(url)
                if url == "https://northbayholdings.test/":
                    return _FakeResponse(html)
                if url == "https://northbayholdings.test/assets/index-123.js":
                    return _FakeResponse(bundle, content_type="application/javascript")
                raise AssertionError(f"Unexpected URL fetch: {url}")

        with patch.object(harvester.httpx, "Client", FakeClient):
            res = harvester.harvest_site("spa-test", "https://northbayholdings.test/")

        self.assertEqual(res.business_name, "Northbay Holdings LLC")
        self.assertEqual(res.email, "hello@northbayholdings.test")
        self.assertEqual(res.status, "enriched")
        self.assertIsNotNone(res.page_text)
        self.assertIn("General contracting and construction capability", res.page_text)
        self.assertIn("Dedicated online storefronts", res.page_text)
        self.assertNotIn("Failed to notify", res.page_text)
        self.assertNotIn("flex-col", res.page_text)
        self.assertNotIn("https://cdn.thirdparty.example/analytics.js", requested_urls)

    def test_classic_html_site_does_not_fetch_scripts(self):
        body_copy = "We operate a full service family auto shop and towing service in Manistee County. " * 6
        html = f"""<html><head><title>Lakeside Auto</title>
        <script type="module" src="/assets/index-123.js"></script></head>
        <body><p>{body_copy}</p></body></html>"""
        requested_urls = []

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def get(self, url, follow_redirects=True):
                requested_urls.append(url)
                return _FakeResponse(html)

        with patch.object(harvester.httpx, "Client", FakeClient):
            res = harvester.harvest_site("classic-test", "https://lakesideauto.test/")

        self.assertEqual(requested_urls, ["https://lakesideauto.test/"])
        self.assertIn("family auto shop", res.page_text or "")


if __name__ == "__main__":
    unittest.main()
