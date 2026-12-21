"""The controller-owned email template links only configured contact details."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sequencer import templates
from sequencer.mailer import _all_by_devoll_logo, _build_message


class TemplateContactLinkTests(unittest.TestCase):
    def test_signature_omits_hardcoded_logo_unless_user_supplies_one(self):
        import tempfile
        from pathlib import Path

        with patch.dict(os.environ, {"OUTREACH_LOGO_PATH": ""}, clear=False):
            self.assertIsNone(_all_by_devoll_logo())
            html = templates._render_html("Hello Baker Roofing team,", "A fixed template body.", "")
            self.assertNotIn("cid:all-by-devoll-logo", html)
            message = _build_message(
                "sender@example.test", "lead@example.test", "hello", "plain text", html)
            related_parts = [part for part in message.walk()
                             if part.get_content_maintype() == "image"]
            self.assertEqual(related_parts, [])

        with tempfile.TemporaryDirectory() as tmp:
            user_logo = Path(tmp) / "company-logo.png"
            user_logo.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
            with patch.dict(os.environ, {"OUTREACH_LOGO_PATH": str(user_logo)}, clear=False):
                logo = _all_by_devoll_logo()
                self.assertEqual(logo, user_logo)
                html = templates._render_html("Hello Baker Roofing team,", "A fixed template body.", "")
                self.assertIn('src="cid:all-by-devoll-logo"', html)
                message = _build_message(
                    "sender@example.test", "lead@example.test", "hello", "plain text", html)
                related_parts = [part for part in message.walk()
                                 if part.get_content_maintype() == "image"]
                self.assertEqual(len(related_parts), 1)
                self.assertEqual(related_parts[0].get("Content-ID"), "<all-by-devoll-logo>")
                self.assertEqual(related_parts[0].get_content_disposition(), "inline")

    def test_email_and_website_link_without_phone(self):
        with patch.dict(templates.OUTREACH_IDENTITY, {
            "phone": "",
            "email": "hello@allbydevoll.test",
            "website": "allbydevoll.test",
        }):
            text = templates._link_contact_details(
                "Email hello@allbydevoll.test, visit https://allbydevoll.test.")
        self.assertIn('href="mailto:hello@allbydevoll.test"', text)
        self.assertIn('href="https://allbydevoll.test"', text)
        self.assertNotIn("tel:", text)

    def test_phone_email_and_website_are_clickable(self):
        with patch.dict(templates.OUTREACH_IDENTITY, {
            "phone": "(231) 555-0100",
            "email": "hello@allbydevoll.test",
            "website": "allbydevoll.test",
        }):
            text = templates._link_contact_details(
                "Phone (231) 555-0100, email hello@allbydevoll.test, "
                "visit https://allbydevoll.test.")
        self.assertIn('href="tel:2315550100"', text)
        self.assertIn('href="mailto:hello@allbydevoll.test"', text)
        self.assertIn('href="https://allbydevoll.test"', text)



    def test_custom_business_without_logo_omits_default_brand_image(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            with (
                patch.dict(templates.OUTREACH_IDENTITY, {"business_name": "North Star Plumbing"}),
                patch.dict(os.environ, {"OUTREACH_LOGO_PATH": ""}, clear=False),
                patch("pathlib.Path.home", return_value=fake_home),
            ):
                html = templates._render_html("Hello Oak Street Bistro team,", "Body.", "")
                self.assertNotIn("all-by-devoll-logo", html)
                msg = _build_message("sender@example.test", "lead@example.test", "hi", "text", html)
                images = [part for part in msg.walk() if part.get_content_maintype() == "image"]
                self.assertEqual(images, [])

            # When a custom PNG logo is configured, embed it with the custom business alt text.
            custom_logo = fake_home / "custom.png"
            custom_logo.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
            with (
                patch.dict(templates.OUTREACH_IDENTITY, {"business_name": "North Star Plumbing"}),
                patch.dict(os.environ, {"OUTREACH_LOGO_PATH": str(custom_logo)}, clear=False),
                patch("pathlib.Path.home", return_value=fake_home),
            ):
                html = templates._render_html("Hello Oak Street Bistro team,", "Body.", "")
                self.assertIn('alt="North Star Plumbing logo"', html)
                msg = _build_message("sender@example.test", "lead@example.test", "hi", "text", html)
                images = [part for part in msg.walk() if part.get_content_maintype() == "image"]
                self.assertEqual(len(images), 1)
                self.assertEqual(images[0].get_payload(decode=True), custom_logo.read_bytes())

if __name__ == "__main__":
    unittest.main()
