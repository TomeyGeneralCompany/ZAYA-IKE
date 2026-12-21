"""Settings are part of the local application, and never expose saved secrets."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import office_settings
import desk

class OfficeSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.old=office_settings.HOME_CONFIG
        office_settings.HOME_CONFIG=Path(self.tmp.name)/".config"/"desk.env"
    def tearDown(self):
        office_settings.HOME_CONFIG=self.old
        self.tmp.cleanup()
    def test_email_settings_save_preserves_other_settings(self):
        office_settings.HOME_CONFIG.parent.mkdir(parents=True,exist_ok=True)
        office_settings.HOME_CONFIG.write_text("ABD_BIND=127.0.0.1\nABD_IMAP_APP_PASSWORD=oldvalue\n")
        d=office_settings.save({"ABD_OWNER_REPORT_TO":"isaiztomey7@gmail.com",
           "ABD_IMAP_USER":"allbydevoll@gmail.com","ABD_IMAP_APP_PASSWORD":""})
        self.assertEqual(d["ABD_BIND"],"127.0.0.1")
        self.assertEqual(d["ABD_IMAP_APP_PASSWORD"],"oldvalue")
        self.assertEqual(office_settings.HOME_CONFIG.stat().st_mode & 0o777,0o600)
        self.assertIn("ABD_BIND=127.0.0.1",office_settings.HOME_CONFIG.read_text())
    def test_updated_gmail_secret_applies_to_outbound_immediately(self):
        with patch.dict(os.environ,{"ABD_REPORT_SMTP_APP_PASSWORD":"oldpassword"},clear=False):
            office_settings.save({"ABD_OWNER_REPORT_TO":"isaiztomey7@gmail.com",
                 "ABD_IMAP_USER":"allbydevoll@gmail.com",
                 "ABD_IMAP_APP_PASSWORD":"newpassword"})
            self.assertEqual(os.environ["ABD_REPORT_SMTP_APP_PASSWORD"],"newpassword")
            self.assertEqual(os.environ["ABD_IMAP_APP_PASSWORD"],"newpassword")
    def test_email_credentials_do_not_echo_in_settings_html(self):
        rendered=office_settings.page({"ABD_OWNER_REPORT_TO":"isaiztomey7@gmail.com",
            "ABD_IMAP_USER":"allbydevoll@gmail.com",
            "ABD_IMAP_APP_PASSWORD":"TOPSECRET"},"saved")
        self.assertIn('action="/settings/save"',rendered)
        self.assertIn("Gmail app password",rendered)
        self.assertNotIn("TOPSECRET",rendered)
    def test_bad_input_does_not_overwrite(self):
        office_settings.save({"ABD_OWNER_REPORT_TO":"isaiztomey7@gmail.com",
            "ABD_IMAP_USER":"allbydevoll@gmail.com"})
        prior=office_settings.HOME_CONFIG.read_text()
        for bad in ("not-an-email","one@example.com\nBAD=1"):
            with self.assertRaises(ValueError):
                office_settings.save({"ABD_OWNER_REPORT_TO":bad})
        self.assertEqual(office_settings.HOME_CONFIG.read_text(),prior)
    def test_gmail_test_does_not_login_without_credentials(self):
        with patch.dict(os.environ,{"ABD_IMAP_APP_PASSWORD":"","ABD_IMAP_USER":""}):
            with self.assertRaises(ValueError):office_settings.test_gmail()
    def test_clickable_gmail_and_bank_panels(self):
        html=office_settings.page({},"")
        self.assertIn("Add Gmail connection",html)
        self.assertIn("Add bank account",html)
        self.assertIn('action="/settings/save-bank"',html)
        self.assertIn('action="/settings/test-gmail"',html)
    def test_bank_account_saves_only_last_four_and_preserves_email(self):
        office_settings.save({"ABD_IMAP_USER":"allbydevoll@gmail.com",
                              "ABD_IMAP_APP_PASSWORD":"credential"})
        result=office_settings.save_bank({"ABD_BANK_NAME":"Local Bank",
            "ABD_BANK_LABEL":"Shop checking",
            "ABD_BANK_LAST4":"4321","ABD_UNUSED_SETTING":"ignored"})
        self.assertEqual(result["ABD_BANK_NAME"],"Local Bank")
        self.assertEqual(result["ABD_BANK_LAST4"],"4321")
        self.assertNotIn("ABD_UNUSED_SETTING",result)
        self.assertEqual(result["ABD_IMAP_APP_PASSWORD"],"credential")
        self.assertEqual(office_settings.HOME_CONFIG.stat().st_mode & 0o777,0o600)
        html=office_settings.page(result,"bank-saved")
        self.assertIn("Local Bank",html)
        self.assertIn("4321",html)
        self.assertNotIn("credential",html)
        self.assertIn('<option value="0" selected>Paused</option>',html)
        self.assertIn('<option value="1">Enabled</option>',html)
    def test_reject_full_account(self):
        with self.assertRaises(ValueError):
            office_settings.save_bank({"ABD_BANK_LAST4":"1234567890"})

    def test_autosend_setting_has_valid_single_selection(self):
        from outreach_settings import section
        paused = section({})
        enabled = section({"OUTREACH_AUTOSEND_ENABLED": "1"})
        self.assertIn('<option value="0" selected>Paused</option>', paused)
        self.assertIn('<option value="1">Enabled</option>', paused)
        self.assertIn('<option value="0">Paused</option>', enabled)
        self.assertIn('<option value="1" selected>Enabled</option>', enabled)

    def test_shop_handler_exposes_settings(self):
        self.assertTrue(hasattr(desk.Handler,"do_GET"))
        self.assertTrue(hasattr(desk.Handler,"do_POST"))

    def test_daily_cap_and_autodraft_batch_validation_and_ui(self):
        from outreach_settings import section
        import readiness
        saved = office_settings.save({
            "OUTREACH_DAILY_SEND_CAP": "25",
            "OUTREACH_AUTODRAFT_BATCH": "6",
            "OUTREACH_AUTOSEND_ENABLED": "1",
        })
        self.assertEqual(saved["OUTREACH_DAILY_SEND_CAP"], "25")
        self.assertEqual(saved["OUTREACH_AUTODRAFT_BATCH"], "6")
        rendered = section(saved)
        self.assertIn('name="OUTREACH_DAILY_SEND_CAP"', rendered)
        self.assertIn('name="OUTREACH_AUTODRAFT_BATCH"', rendered)
        self.assertIn('value="25"', rendered)
        items = {item["key"]: item for item in readiness.check(saved, live=False)}
        self.assertIn("25/day", items["autosend"]["detail"])
        with self.assertRaises(ValueError):
            office_settings.save({"OUTREACH_DAILY_SEND_CAP": "0"})
        with self.assertRaises(ValueError):
            office_settings.save({"OUTREACH_DAILY_SEND_CAP": "999"})
        with self.assertRaises(ValueError):
            office_settings.save({"OUTREACH_AUTODRAFT_BATCH": "100"})

    def test_discovery_settings_validation_and_masked_api_key(self):
        from outreach_settings import section
        saved = office_settings.save({
            "OUTREACH_DISCOVERY_ENABLED": "1",
            "OUTREACH_DISCOVERY_INTERVAL_HOURS": "24",
            "OUTREACH_DISCOVERY_QUERIES": "welding in Manistee MI\nauto repair in Manistee MI",
            "GOOGLE_PLACES_API_KEY": "AIzaSecretTestKey123",
        })
        self.assertEqual(saved["OUTREACH_DISCOVERY_INTERVAL_HOURS"], "24")
        self.assertEqual(
            saved["OUTREACH_DISCOVERY_QUERIES"],
            "welding in Manistee MI; auto repair in Manistee MI",
        )
        # Blank key on subsequent save preserves saved secret
        kept = office_settings.save({"GOOGLE_PLACES_API_KEY": ""})
        self.assertEqual(kept["GOOGLE_PLACES_API_KEY"], "AIzaSecretTestKey123")
        rendered = section(kept)
        self.assertIn('name="OUTREACH_DISCOVERY_ENABLED"', rendered)
        self.assertIn('name="OUTREACH_DISCOVERY_QUERIES"', rendered)
        self.assertNotIn("AIzaSecretTestKey123", rendered)
        with self.assertRaises(ValueError):
            office_settings.save({"OUTREACH_DISCOVERY_INTERVAL_HOURS": "0"})
        with self.assertRaises(ValueError):
            office_settings.save({"OUTREACH_DISCOVERY_ENABLED": "maybe"})


    def test_power_dialer_settings_validation_masking_and_backup_redaction(self):
        from outreach_settings import section
        import backup_manager
        import readiness

        sid = "AC" + ("12" * 16)
        saved = office_settings.save({
            "TWILIO_ACCOUNT_SID": sid,
            "TWILIO_AUTH_TOKEN": "supersecret-twilio-token",
            "TWILIO_FROM_NUMBER": "+12315550100",
            "OUTREACH_DIALER_AGENT_PHONE": "(231) 555-0199",
            "OUTREACH_DIALER_MODE": "agent_first",
            "OUTREACH_DIALER_DAILY_CAP": "35",
            "OUTREACH_DIALER_WHISPER": "1",
        })
        self.assertEqual(saved["TWILIO_ACCOUNT_SID"], sid)
        self.assertEqual(saved["OUTREACH_DIALER_MODE"], "agent_first")
        self.assertEqual(saved["OUTREACH_DIALER_DAILY_CAP"], "35")

        # Blank auth token preserves existing secret
        kept = office_settings.save({"TWILIO_AUTH_TOKEN": ""})
        self.assertEqual(kept["TWILIO_AUTH_TOKEN"], "supersecret-twilio-token")

        # Rendered settings HTML never exposes auth token
        rendered = section(kept)
        self.assertIn('name="TWILIO_ACCOUNT_SID"', rendered)
        self.assertIn('name="OUTREACH_DIALER_AGENT_PHONE"', rendered)
        self.assertIn("http://127.0.0.1:5050/dialer", rendered)
        self.assertNotIn("supersecret-twilio-token", rendered)

        # Readiness reports Power dialer bridge ready
        items = {item["key"]: item for item in readiness.check(kept, live=False)}
        self.assertTrue(items["dialer"]["ok"])
        self.assertIn("+12315550100", items["dialer"]["detail"])

        # Backups strip TWILIO_AUTH_TOKEN
        redacted = backup_manager._safe_settings_snapshot(kept)
        self.assertNotIn("TWILIO_AUTH_TOKEN", redacted)

        # Invalid inputs rejected
        with self.assertRaises(ValueError):
            office_settings.save({"TWILIO_ACCOUNT_SID": "BAD_SID"})
        with self.assertRaises(ValueError):
            office_settings.save({"TWILIO_FROM_NUMBER": "911"})
        with self.assertRaises(ValueError):
            office_settings.save({"OUTREACH_DIALER_MODE": "robocall"})
        with self.assertRaises(ValueError):
            office_settings.save({"OUTREACH_DIALER_DAILY_CAP": "0"})

if __name__=="__main__":unittest.main()
