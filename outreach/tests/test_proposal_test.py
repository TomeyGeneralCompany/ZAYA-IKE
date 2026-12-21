"""Website proposal previews run the controller and never send or queue mail."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Flask
from webui.prospects import bp


class ProposalTestRouteTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(bp)
        self.client = app.test_client()

    def test_preview_returns_all_three_rendered_emails_without_sending(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            user_logo = Path(tmp) / 'logo.png'
            user_logo.write_bytes(b'\x89PNG\r\n\x1a\n' + b'\x00' * 32)
            with patch.dict(os.environ, {'OUTREACH_LOGO_PATH': str(user_logo)}, clear=False), \
                 patch("webui.prospects.harvest_site",
                       return_value=SimpleNamespace(
                           page_text="Verified public website text. " * 15,
                           email="office@business.example.test",
                           source="https://business.example.test/contact",
                       )) as harvest, \
                 patch("webui.prospects.llm_writer.compose_emails",
                       return_value='{"version":5,"steps":[{"service_ids":["routine_trash"]},{"service_ids":["snow_removal"]},{"service_ids":["cleanouts"]}],"gate_checklist":{"all_paragraphs_passed_sequential_gate":true}}') as compose, \
                 patch("webui.prospects.templates.render_email",
                       return_value=("Email subject", "Finished proposal body", '<img src="cid:all-by-devoll-logo">')) as render, \
                 patch("webui.prospects.mailer.send_email",
                       side_effect=AssertionError("preview must never send email")) as send:
                response = self.client.post("/api/prospects/preview-proposal", json={
                    "website": "https://business.example.test",
                    "category": "jewelry store",
                    "name": "Example Jewelry",
                })
                repeated = self.client.post("/api/prospects/preview-proposal", json={
                    "website": "https://business.example.test",
                    "category": "jewelry store",
                    "name": "Example Jewelry",
                })

        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(harvest.call_args.args[1], "https://business.example.test")
        self.assertEqual(compose.call_args.args[0]["category"], "jewelry store")
        self.assertEqual(compose.call_args.args[0]["name"], "Example Jewelry")
        self.assertEqual(repeated.status_code, 200, repeated.get_json())
        self.assertEqual(render.call_count, 6)
        self.assertEqual(
            compose.call_args_list[0].args[0]["place_key"],
            compose.call_args_list[1].args[0]["place_key"],
        )
        result = response.get_json()
        self.assertFalse(result["sent"])
        self.assertFalse(result["saved"])
        self.assertEqual(result["recipient"], "office@business.example.test")
        self.assertEqual(result["recipient_source"], "https://business.example.test/contact")
        self.assertEqual(result["recipient_source_url"], "https://business.example.test/contact")
        self.assertEqual([email["number"] for email in result["emails"]], [1, 2, 3])
        self.assertIn("Finished proposal body", result["emails"][0]["body"])
        self.assertIn("data:image/png;base64,", result["emails"][0]["html"])
        send.assert_not_called()

    def test_blocked_controller_returns_error_without_sending(self):
        with patch("webui.prospects.harvest_site",
                   return_value=SimpleNamespace(page_text="Verified public website text. " * 15)), \
             patch("webui.prospects.llm_writer.compose_emails", return_value=None), \
             patch("webui.prospects.mailer.send_email") as send:
            response = self.client.post("/api/prospects/preview-proposal", json={
                "website": "https://business.example.test",
                "category": "jewelry store",
            })
        self.assertEqual(response.status_code, 422)
        send.assert_not_called()

    def test_preview_does_not_require_smtp_or_test_recipient(self):
        with patch("webui.prospects.harvest_site",
                   return_value=SimpleNamespace(page_text="Verified public website text. " * 15)), \
             patch("webui.prospects.llm_writer.compose_emails",
                   return_value='{"version":5,"steps":[{"service_ids":["routine_trash"]},{"service_ids":["routine_trash"]},{"service_ids":["routine_trash"]}],"gate_checklist":{}}'), \
             patch("webui.prospects.templates.render_email",
                   return_value=("subject", "body", "<p>body</p>")), \
             patch("webui.prospects.mailer.send_email") as send:
            response = self.client.post("/api/prospects/preview-proposal", json={
                "website": "https://business.example.test",
            })
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertIsNone(response.get_json()["recipient"])
        send.assert_not_called()

    def test_invalid_private_ip_never_fetches(self):
        with patch("webui.prospects.harvest_site") as harvest:
            response = self.client.post("/api/prospects/preview-proposal", json={
                "website": "http://127.0.0.1/",
            })
        self.assertEqual(response.status_code, 400)
        harvest.assert_not_called()


    def test_live_send_pipeline_quick_mode_sends_one_email_and_checks_imap(self):
        from unittest.mock import MagicMock
        from sequencer import mailer

        fake_imap = MagicMock()
        fake_imap.select.return_value = ("OK", [b"12"])
        fake_imap.search.return_value = ("OK", [b"12"])
        with (
            patch.dict(os.environ, {
                "SMTP_EMAIL": "tomeygeneralcompanyllc@gmail.com",
                "SMTP_APP_PASSWORD": "abcd efgh ijkl mnop",
            }, clear=False),
            patch("webui.prospects.mailer.send_email", return_value=mailer.SendResult(status="sent")) as mock_send,
            patch("webui.prospects.imaplib.IMAP4_SSL", return_value=fake_imap),
            patch("webui.prospects.time.sleep"),
        ):
            resp = self.client.post("/api/prospects/test-send-pipeline", json={
                "mode": "quick",
                "recipient": "tomeygeneralcompanyllc@gmail.com",
            })
        self.assertEqual(resp.status_code, 200, resp.get_json())
        body = resp.get_json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["sent"])
        self.assertFalse(body["saved"])
        self.assertEqual(body["to_email"], "tomeygeneralcompanyllc@gmail.com")
        self.assertTrue(body["imap"]["ok"])
        self.assertTrue(body["imap"]["delivered_visible_in_inbox"])
        self.assertEqual(mock_send.call_count, 1)
        self.assertFalse(mock_send.call_args.kwargs["dry_run"])

    def test_live_send_pipeline_full_mode_drafts_with_qwen_and_sends_email_1(self):
        from unittest.mock import MagicMock
        from sequencer import mailer

        fake_imap = MagicMock()
        fake_imap.select.return_value = ("OK", [b"3"])
        fake_imap.search.return_value = ("OK", [b"3"])
        with (
            patch.dict(os.environ, {
                "SMTP_EMAIL": "tomeygeneralcompanyllc@gmail.com",
                "SMTP_APP_PASSWORD": "abcd efgh ijkl mnop",
            }, clear=False),
            patch("webui.prospects.harvest_site", return_value=SimpleNamespace(
                page_text="Verified retail and commercial operations text. " * 15,
                business_name="Tomey General Company LLC",
            )),
            patch("webui.prospects.llm_writer.compose_emails",
                  return_value='{"version":5,"steps":[{"service_ids":["routine_trash"]},{"service_ids":["cleanouts"]},{"service_ids":["snow_removal"]}],"gate_checklist":{"all_paragraphs_passed_sequential_gate":true}}'),
            patch("webui.prospects.templates.render_email",
                  return_value=("a local service question", "Hi, this is Isaiz.", "<p>Hi, this is Isaiz.</p>")),
            patch("webui.prospects.mailer.send_email", return_value=mailer.SendResult(status="sent")) as mock_send,
            patch("webui.prospects.imaplib.IMAP4_SSL", return_value=fake_imap),
            patch("webui.prospects.time.sleep"),
        ):
            resp = self.client.post("/api/prospects/test-send-pipeline", json={
                "mode": "full",
                "recipient": "tomeygeneralcompanyllc@gmail.com",
                "website": "https://tomeygeneralcompanyllc.com/",
                "name": "Tomey General Company LLC",
            })
        self.assertEqual(resp.status_code, 200, resp.get_json())
        body = resp.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["subject"], "[El Grande Test] a local service question")
        self.assertEqual(mock_send.call_count, 1)

    def test_live_send_pipeline_rejects_bad_email_and_missing_creds(self):
        resp = self.client.post("/api/prospects/test-send-pipeline", json={
            "mode": "quick",
            "recipient": "not-an-email",
        })
        self.assertEqual(resp.status_code, 400)
        with patch.dict(os.environ, {"SMTP_EMAIL": "", "SMTP_APP_PASSWORD": ""}, clear=False),              patch("webui.prospects.mailer._credentials", return_value=("", "")):
            resp2 = self.client.post("/api/prospects/test-send-pipeline", json={
                "mode": "quick",
                "recipient": "tomeygeneralcompanyllc@gmail.com",
            })
        self.assertEqual(resp2.status_code, 400)


if __name__ == "__main__":
    unittest.main()
