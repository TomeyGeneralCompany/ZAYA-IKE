"""Tests for the personal El Grande floating cloud companion ("Cloudie")."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "outreach"))

from webui.cloud_buddy import CLOUD_BUDDY_JS, CLOUD_BUDDY_TAG, inject_cloud_buddy  # noqa: E402


class CloudBuddyTests(unittest.TestCase):
    def test_inject_is_idempotent_and_case_insensitive(self):
        html = "<html><body><h1>Hello</h1></body></html>"
        once = inject_cloud_buddy(html)
        self.assertIn(CLOUD_BUDDY_TAG, once)
        self.assertEqual(once.count("/cloud-buddy.js"), 1)
        self.assertEqual(inject_cloud_buddy(once), once)

        upper = "<html><BODY><p>Hi</p></BODY></html>"
        self.assertIn(CLOUD_BUDDY_TAG, inject_cloud_buddy(upper))

    def test_inject_skips_fragments_without_body(self):
        frag = "<div>just a fragment</div>"
        self.assertEqual(inject_cloud_buddy(frag), frag)

    def test_script_has_core_companion_behaviors_and_no_external_urls(self):
        for marker in (
            "egcb-stage",
            "egcb-eyes-open",
            "egcb-eyes-happy",
            "egcb-eyes-sleep",
            "egcb-restore",
            "prefers-reduced-motion",
            "requestAnimationFrame",
        ):
            self.assertIn(marker, CLOUD_BUDDY_JS)
        self.assertNotIn("https://", CLOUD_BUDDY_JS.replace("http://www.w3.org/2000/svg", ""))
        self.assertNotIn("http://", CLOUD_BUDDY_JS.replace("http://www.w3.org/2000/svg", ""))


if __name__ == "__main__":
    unittest.main()
