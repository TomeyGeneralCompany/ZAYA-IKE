"""Tests for El Grande's saved outreach email template library."""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import email_templates
import office_settings
import outreach_settings


class EmailTemplatesTests(unittest.TestCase):
    def setUp(self):
        self._orig_env = dict(os.environ)
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "desk.env"
        self.patcher = patch.object(office_settings, "HOME_CONFIG", self.cfg_path)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()
        os.environ.clear()
        os.environ.update(self._orig_env)

    def test_builtin_templates_are_brand_neutral_and_activatable(self):
        templates = email_templates.list_templates({})
        self.assertGreaterEqual(len(templates), 5)
        self.assertTrue(templates[0]["active"])
        for tpl in templates:
            self.assertTrue(tpl["builtin"])
            combined = " ".join(str(v) for v in tpl.values()).lower()
            self.assertNotIn("all by devoll", combined)
            activated = email_templates.activate_template(tpl["id"])
            self.assertEqual(activated["id"], tpl["id"])
            saved = office_settings.existing()
            self.assertEqual(saved["OUTREACH_TEMPLATE_GREETING"], tpl["greeting"])
            self.assertEqual(saved["OUTREACH_TEMPLATE_CLOSING"], tpl["closing"])
            self.assertEqual(email_templates.active_template_name(saved), tpl["name"])

    def test_create_edit_duplicate_activate_and_delete_custom_template(self):
        created = email_templates.save_template({
            "name": "Winter Snow & Fleet Pitch",
            "category": "Seasonal",
            "description": "Pitch for commercial lots and work trucks.",
            "greeting": "Hi, this is {sender} from {company}.",
            "intro": "We are a {tagline} in {location} offering {services}.",
            "research_intro": "We checked out your website and think we can help with:",
            "invitation": "Reach us anytime:\nReply to {email}\nCall {phone}\nVisit {website}",
            "closing": "Thank you, and have a blessed day.",
            "subjects": "winter lot support | quick follow-up | closing the loop",
            "model_instructions": "Keep it brief and mention winter readiness.",
            "reply_note": "Reply UNSUBSCRIBE anytime to opt out.",
        })
        self.assertFalse(created["builtin"])
        self.assertEqual(created["id"], "winter-snow-fleet-pitch")
        self.assertIn(" || ", created["invitation"])

        store_file = self.cfg_path.parent / "email_templates.json"
        self.assertTrue(store_file.exists())
        mode = stat.S_IMODE(os.stat(store_file).st_mode)
        self.assertEqual(mode, 0o600)

        # Update in place keeps the same ID
        updated = email_templates.save_template({
            **created,
            "name": "Winter Snow & Fleet Pitch v2",
            "closing": "Thanks so much, and have a blessed day.",
        })
        self.assertEqual(updated["id"], created["id"])
        self.assertEqual(updated["name"], "Winter Snow & Fleet Pitch v2")

        # Activate into desk.env
        email_templates.activate_template(updated["id"])
        saved = office_settings.existing()
        self.assertEqual(saved["OUTREACH_TEMPLATE_CLOSING"], "Thanks so much, and have a blessed day.")
        self.assertEqual(email_templates.active_template_name(saved), "Winter Snow & Fleet Pitch v2")

        # Duplicate creates a distinct custom copy
        copied = email_templates.duplicate_template(updated["id"])
        self.assertNotEqual(copied["id"], updated["id"])
        self.assertIn("(Copy)", copied["name"])

        # Delete custom succeeds; delete built-in fails
        email_templates.delete_template(copied["id"])
        self.assertIsNone(email_templates.get_template(copied["id"]))
        with self.assertRaises(ValueError):
            email_templates.delete_template("first-contact-local")

    def test_validation_rejects_forbidden_chars_and_bad_greeting(self):
        base = {
            "name": "Bad Template",
            "greeting": "Hi, this is {sender} from {company}.",
            "intro": "We serve {location} with {services}.",
            "research_intro": "We looked at your website and can help with:",
            "invitation": "Email {email} or visit {website}",
            "closing": "Thank you, and have a blessed day.",
        }
        # Forbidden quote (breaks desk.env)
        with self.assertRaises(ValueError):
            email_templates.save_template({**base, "intro": 'We "really" serve {location}.'})
        # Forbidden percent
        with self.assertRaises(ValueError):
            email_templates.save_template({**base, "intro": "Save 50% in {location}."})
        # Invalid greeting opening
        with self.assertRaises(ValueError):
            email_templates.save_template({**base, "greeting": "Yo there!"})
        # Empty name
        with self.assertRaises(ValueError):
            email_templates.save_template({**base, "name": "   "})

    def test_render_page_escapes_html_and_includes_nonce_and_settings_link(self):
        email_templates.save_template({
            "name": "Safe <script>alert(1)</script> Template",
            "category": "<b>Retail</b>",
            "description": "Uses safe escaping",
            "greeting": "Hi, this is {sender} from {company}.",
            "intro": "We serve {location} with {services}.",
            "research_intro": "We looked at your website and believe we can help with:",
            "invitation": "Email {email} || Visit {website}",
            "closing": "Thank you, and have a blessed day.",
        })
        page = email_templates.render_page(
            {"OUTREACH_BUSINESS_NAME": "North Star Co", "OUTREACH_FROM_NAME": "Sam"},
            status="saved",
            nonce="test-nonce-123",
        )
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertIn('<script nonce="test-nonce-123">', page)
        self.assertIn("Qwen fills ONLY", page)
        self.assertNotIn("all by devoll", page.lower())

        # outreach_settings section links to /settings/templates and shows active template name
        sec = outreach_settings.section({})
        self.assertIn("/settings/templates", sec)
        self.assertIn("Standard First-Contact Outreach", sec)



    def test_http_template_library_routes_end_to_end(self):
        import http.client
        from threading import Thread
        from urllib.parse import urlencode
        import desk

        db_path = Path(self.tmp.name) / "desk.db"
        with patch.object(desk, "DB", db_path), patch.object(desk.subprocess, "run") as mock_sub:
            desk.init()
            with desk.ThreadingHTTPServer(("127.0.0.1", 0), desk.Handler) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()
                port = server.server_port
                try:
                    def req(method, path, form=None):
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        headers = {"Origin": f"http://127.0.0.1:{port}"}
                        body = None
                        if form is not None:
                            body = urlencode(form).encode("utf-8")
                            headers["Content-Type"] = "application/x-www-form-urlencoded"
                        conn.request(method, path, body=body, headers=headers)
                        resp = conn.getresponse()
                        text = resp.read().decode("utf-8", errors="replace")
                        hdrs = dict(resp.getheaders())
                        conn.close()
                        return resp.status, hdrs, text

                    code, hdrs, body = req("GET", "/settings/templates")
                    self.assertEqual(code, 200)
                    self.assertIn("Outreach Email Templates", body)
                    csp = hdrs.get("Content-Security-Policy", "")
                    self.assertIn("script-src 'nonce-", csp)

                    # Save & activate a custom template
                    code, hdrs, _ = req("POST", "/settings/templates/save", {
                        "name": "Local Retail Outreach",
                        "category": "Retail",
                        "description": "Custom storefront pitch",
                        "greeting": "Hi, this is {sender} from {company}.",
                        "intro": "We are a {tagline} in {location} offering {services}.",
                        "research_intro": "We looked at your website and think we can help with:",
                        "invitation": "Reply to {email}\nCall {phone}\nVisit {website}",
                        "closing": "Thank you, and have a blessed day.",
                        "subjects": "local retail help | follow up | final note",
                        "model_instructions": "Keep it short.",
                        "reply_note": "Reply UNSUBSCRIBE anytime.",
                        "activate_now": "1",
                    })
                    self.assertEqual(code, 303)
                    self.assertEqual(hdrs.get("Location"), "/settings/templates?status=saved-activated")
                    self.assertEqual(
                        office_settings.existing().get("OUTREACH_TEMPLATE_SUBJECTS"),
                        "local retail help | follow up | final note",
                    )

                    # Duplicate it
                    code, hdrs, _ = req("POST", "/settings/templates/duplicate", {
                        "id": "local-retail-outreach",
                    })
                    self.assertEqual(code, 303)
                    self.assertIn("status=duplicated", hdrs.get("Location", ""))

                    # Switch active back to a starter preset
                    code, hdrs, _ = req("POST", "/settings/templates/activate", {
                        "id": "contractors-trades",
                    })
                    self.assertEqual(code, 303)
                    self.assertEqual(hdrs.get("Location"), "/settings/templates?status=activated")
                    self.assertEqual(
                        email_templates.active_template_name(office_settings.existing()),
                        "Contractors, Builders & Trade Shops",
                    )

                    # Delete custom template succeeds
                    code, hdrs, _ = req("POST", "/settings/templates/delete", {
                        "id": "local-retail-outreach",
                    })
                    self.assertEqual(code, 303)
                    self.assertEqual(hdrs.get("Location"), "/settings/templates?status=deleted")
                    self.assertIsNone(email_templates.get_template("local-retail-outreach"))
                    self.assertTrue(mock_sub.called)
                finally:
                    server.shutdown()
                    worker.join(timeout=5)


    def test_parse_and_import_bracketed_templates(self):
        raw_tomey = (
            "Hi, this is Isaiz Tomey, Owner/Managing Member of Tomey General Company.\n\n"
            "Tomey General Company is a local family-owned operations company built on honesty, "
            "hard work, and dependable local service.\n\n"
            "[At {prospect_name}, write two brief sentences explaining which services fit their site.]\n\n"
            "Well, we thank you for your time and we hope to hear back from you soon. Have a blessed day,\n"
            "Isaiz Tomey\n"
            "Owner/Managing Member, Tomey General Company"
        )
        parsed = email_templates.parse_bracketed_template(raw_tomey)
        self.assertEqual(
            parsed["greeting"],
            "Hi, this is Isaiz Tomey, Owner/Managing Member of Tomey General Company.",
        )
        self.assertIn("honesty, hard work", parsed["intro"])
        self.assertEqual(parsed["research_intro"], "")
        self.assertEqual(parsed["invitation"], "")
        self.assertEqual(parsed["qwen_prefix"], "At {prospect_name},")
        self.assertEqual(
            parsed["model_instructions"],
            "write two brief sentences explaining which services fit their site.",
        )
        self.assertIn(" || Isaiz Tomey || Owner/Managing Member, Tomey General Company", parsed["closing"])

        parsed_bare = email_templates.parse_bracketed_template(
            "Hi {prospect_name},\n\nWe serve local businesses.\n\n[QWEN]\n\nThank you."
        )
        self.assertEqual(parsed_bare["qwen_prefix"], "For {prospect_name},")
        self.assertEqual(parsed_bare["model_instructions"], "")

        parsed_pipe = email_templates.parse_bracketed_template(
            "Hi {prospect_name},\n\nWe serve local businesses.\n\n"
            "[For your team at {prospect_name}, | Focus on reliability.]\n\nThank you."
        )
        self.assertEqual(parsed_pipe["qwen_prefix"], "For your team at {prospect_name},")
        self.assertEqual(parsed_pipe["model_instructions"], "Focus on reliability.")

        with self.assertRaises(ValueError):
            email_templates.parse_bracketed_template("Hi team,\n\nNo brackets here.\n\nThanks.")
        with self.assertRaises(ValueError):
            email_templates.parse_bracketed_template("Hi team,\n\nIntro.\n\n[QWEN]\n\n[QWEN]\n\nThanks.")

        saved = email_templates.import_bracketed_template({
            "name": "Tomey General Direct",
            "category": "Holding Company",
            "bracketed_text": raw_tomey,
        })
        email_templates.activate_template(saved["id"])
        self.assertEqual(office_settings.existing().get("OUTREACH_TEMPLATE_QWEN_PREFIX"), "At {prospect_name},")

    def test_http_bracketed_template_import_route(self):
        import http.client
        from threading import Thread
        from urllib.parse import urlencode
        import desk

        raw_tomey = (
            "Hi, this is Isaiz Tomey, Owner/Managing Member of Tomey General Company.\n\n"
            "Tomey General Company is a local family-owned operations company built on honesty, "
            "hard work, and dependable local service.\n\n"
            "[At {prospect_name}, write two brief sentences explaining which services fit their site.]\n\n"
            "Well, we thank you for your time and we hope to hear back from you soon. Have a blessed day,\n"
            "Isaiz Tomey\n"
            "Owner/Managing Member, Tomey General Company"
        )
        db_path = Path(self.tmp.name) / "desk_import.db"
        with patch.object(desk, "DB", db_path), patch.object(desk.subprocess, "run") as mock_sub:
            desk.init()
            with desk.ThreadingHTTPServer(("127.0.0.1", 0), desk.Handler) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()
                port = server.server_port
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    body = urlencode({
                        "name": "Tomey General Company Intro",
                        "category": "Holding Company",
                        "bracketed_text": raw_tomey,
                        "subjects": "introduction from Tomey General Company | quick follow-up | closing the loop",
                        "activate_now": "1",
                    }).encode("utf-8")
                    conn.request("POST", "/settings/templates/import", body=body, headers={
                        "Origin": f"http://127.0.0.1:{port}",
                        "Content-Type": "application/x-www-form-urlencoded",
                    })
                    resp = conn.getresponse()
                    resp.read()
                    hdrs = dict(resp.getheaders())
                    conn.close()
                    self.assertEqual(resp.status, 303)
                    self.assertEqual(hdrs.get("Location"), "/settings/templates?status=saved-activated")
                    saved_env = office_settings.existing()
                    self.assertEqual(saved_env.get("OUTREACH_TEMPLATE_QWEN_PREFIX"), "At {prospect_name},")
                    self.assertEqual(saved_env.get("OUTREACH_TEMPLATE_RESEARCH_INTRO"), "")
                    self.assertEqual(saved_env.get("OUTREACH_TEMPLATE_INVITATION"), "")
                    self.assertIn("Owner/Managing Member, Tomey General Company", saved_env.get("OUTREACH_TEMPLATE_CLOSING", ""))
                    self.assertTrue(mock_sub.called)
                finally:
                    server.shutdown()
                    worker.join(timeout=5)

if __name__ == "__main__":
    unittest.main()
