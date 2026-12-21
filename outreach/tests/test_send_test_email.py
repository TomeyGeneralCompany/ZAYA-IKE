"""Unit tests for the live single-recipient test-email delivery helper."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import send_test_email
from sequencer import mailer


class SendTestEmailTests(unittest.TestCase):
    def test_requires_valid_recipient_and_credentials(self):
        with self.assertRaises(ValueError):
            send_test_email.send_and_verify(
                to_email="not-an-email",
                website="https://example.test",
            )
        with patch.dict(os.environ, {"SMTP_EMAIL": "", "SMTP_APP_PASSWORD": ""}, clear=False):
            with self.assertRaises(RuntimeError):
                send_test_email.send_and_verify(
                    to_email="tomeygeneralcompanyllc@gmail.com",
                    website="https://example.test",
                )

    def test_sends_single_email_and_checks_imap(self):
        fake_preview = {
            "ok": True,
            "emails": [{
                "number": 1,
                "subject": "a local service question",
                "body": (
                    "Hi, this is Isaiz Tomey from Tomey General Company.\n\n"
                    "We are a local service company.\n\n"
                    "Thank you, and have a blessed day.\n\n"
                    "--\nNot a fit? Just reply UNSUBSCRIBE."
                ),
            }],
        }
        fake_imap = MagicMock()
        fake_imap.select.return_value = ("OK", [b"5"])
        fake_imap.search.return_value = ("OK", [b"5"])
        with (
            patch.dict(os.environ, {
                "SMTP_EMAIL": "tomeygeneralcompanyllc@gmail.com",
                "SMTP_APP_PASSWORD": "abcd efgh ijkl mnop",
            }, clear=False),
            patch.object(send_test_email.preview_proposal, "generate_preview", return_value=fake_preview),
            patch.object(mailer, "send_email", return_value=mailer.SendResult(status="sent")) as mock_send,
            patch.object(send_test_email.imaplib, "IMAP4_SSL", return_value=fake_imap),
            patch.object(send_test_email.time, "sleep"),
        ):
            res = send_test_email.send_and_verify(
                to_email="tomeygeneralcompanyllc@gmail.com",
                website="https://tomeygeneralcompanyllc.com/",
                business_name="Tomey General Company LLC",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["smtp_status"], "sent")
            self.assertTrue(res["imap_ok"])
            self.assertTrue(res["delivered_visible_in_inbox"])
            self.assertEqual(mock_send.call_count, 1)
            self.assertEqual(mock_send.call_args.kwargs["dry_run"], False)
            self.assertIn("html_body", mock_send.call_args.kwargs)


if __name__ == "__main__":
    unittest.main()
