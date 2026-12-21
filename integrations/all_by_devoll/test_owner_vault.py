"""Tests for the BitLocker-style Dual-Factor Owner Vault and tamper protections."""

from contextlib import closing
from datetime import date
from decimal import Decimal
import http.client
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from urllib.parse import urlencode

import desk
import job_reports
import office_settings
import owner_vault
import setup_wizard
import staff_auth
import trade_config


class OwnerVaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_db = desk.DB
        self.orig_home_cfg = office_settings.HOME_CONFIG
        self.orig_env = dict(os.environ)

        desk.DB = self.root / "desk.db"
        office_settings.HOME_CONFIG = self.root / "desk.env"
        os.environ["ABD_DB_PATH"] = str(desk.DB)
        os.environ.pop("ABD_OWNER_REPORT_TO", None)
        os.environ.pop("EL_GRANDE_PARENT_NAME", None)
        os.environ.pop("EL_GRANDE_PARENT_SPLIT_PCT", None)
        desk.init()

    def tearDown(self):
        desk.DB = self.orig_db
        office_settings.HOME_CONFIG = self.orig_home_cfg
        os.environ.clear()
        os.environ.update(self.orig_env)
        self.tmp.cleanup()

    def _seal_default(self, **overrides):
        cfg = {
            "ABD_OWNER_REPORT_TO": "boss@tomeygeneral.com",
            "EL_GRANDE_OWNER_REPORT_PHONE": "+15551234567",
            "EL_GRANDE_OWNER_REPORT_CHANNEL": "email",
            "EL_GRANDE_OWNER_REPORT_SCHEDULE": "every_job_plus_both",
            "EL_GRANDE_OWNER_REPORT_SCOPE": "full",
            "EL_GRANDE_PARENT_NAME": "Tomey General",
            "EL_GRANDE_PARENT_SPLIT_PCT": "20",
        }
        cfg.update(overrides)
        with closing(desk.db()) as con, con:
            return owner_vault.seal_vault(
                con,
                password="OwnerSuperSecret#2026",
                confirm_password="OwnerSuperSecret#2026",
                initial_settings=cfg,
            )

    def test_key_generation_normalization_and_no_plaintext_storage(self):
        key = owner_vault.generate_auth_key()
        groups = key.split("-")
        self.assertEqual(len(groups), 8)
        self.assertTrue(all(len(g) == 6 for g in groups))
        # Normalization accepts lowercase and stripped hyphens/spaces
        raw_no_dash = key.replace("-", "").lower()
        self.assertEqual(owner_vault.normalize_auth_key(raw_no_dash), key)
        with self.assertRaises(ValueError):
            owner_vault.normalize_auth_key("TOO-SHORT")

        auth_key, _tok = self._seal_default()
        with closing(desk.db()) as con:
            row = con.execute("SELECT * FROM owner_vault_config WHERE id = 1").fetchone()
            self.assertEqual(int(row["sealed"]), 1)
            self.assertTrue(row["password_hash"].startswith("scrypt$"))
            self.assertTrue(row["auth_key_hash"].startswith("scrypt$"))
            # Plaintext password and 48-char key are NEVER stored anywhere
            raw_db_text = repr(dict(row))
            self.assertNotIn("OwnerSuperSecret#2026", raw_db_text)
            self.assertNotIn(auth_key, raw_db_text)
            self.assertNotIn(auth_key.replace("-", ""), raw_db_text)
            self.assertEqual(owner_vault.verify_settings_integrity(con), [])

    def test_dual_factor_unlock_and_lockout(self):
        auth_key, _tok = self._seal_default()
        wrong_key = owner_vault.generate_auth_key()
        self.assertNotEqual(auth_key, wrong_key)

        with closing(desk.db()) as con, con:
            # Right password + wrong key -> fail
            with self.assertRaises(PermissionError):
                owner_vault.unlock_vault(con, password="OwnerSuperSecret#2026", auth_key=wrong_key)
            # Wrong password + right key -> fail
            with self.assertRaises(PermissionError):
                owner_vault.unlock_vault(con, password="WrongPassword999!", auth_key=auth_key)
            # Right password + empty key -> fail
            with self.assertRaises(PermissionError):
                owner_vault.unlock_vault(con, password="OwnerSuperSecret#2026", auth_key="")
            # Empty password + right key -> fail
            with self.assertRaises(PermissionError):
                owner_vault.unlock_vault(con, password="", auth_key=auth_key)

            # 5th failure triggers lockout
            with self.assertRaises(PermissionError) as ctx:
                owner_vault.unlock_vault(con, password="WrongPassword999!", auth_key=wrong_key)
            self.assertIn("locked", str(ctx.exception).lower())

            # Even valid password + valid key is blocked while locked out
            with self.assertRaises(PermissionError) as ctx2:
                owner_vault.unlock_vault(con, password="OwnerSuperSecret#2026", auth_key=auth_key)
            self.assertIn("temporarily locked", str(ctx2.exception).lower())

            # Audit log recorded the failures
            audits = owner_vault.recent_vault_audit(con, limit=20)
            actions = [a["action"] for a in audits]
            self.assertIn("owner_vault_unlock_failed", actions)
            self.assertIn("owner_vault_unlock_blocked", actions)

            # Clear lockout window and verify BOTH right succeeds (even lowercase no dashes)
            con.execute("UPDATE owner_vault_config SET failed_attempts = 0, locked_until = '' WHERE id = 1")
            session_tok = owner_vault.unlock_vault(
                con,
                password="OwnerSuperSecret#2026",
                auth_key=auth_key.replace("-", "").lower(),
            )
            self.assertTrue(
                owner_vault.verify_vault_session_from_cookie(con, f"{owner_vault.VAULT_COOKIE}={session_tok}")
            )

    def test_key_rotation_invalidates_old_key_and_sessions(self):
        old_key, old_tok = self._seal_default()
        with closing(desk.db()) as con, con:
            new_key, new_tok = owner_vault.rotate_vault_credentials(
                con,
                current_password="OwnerSuperSecret#2026",
                current_auth_key=old_key,
                new_password="BrandNewVaultPass#2027",
                confirm_new_password="BrandNewVaultPass#2027",
            )
            self.assertNotEqual(old_key, new_key)
            self.assertFalse(
                owner_vault.verify_vault_session_from_cookie(con, f"{owner_vault.VAULT_COOKIE}={old_tok}")
            )
            self.assertTrue(
                owner_vault.verify_vault_session_from_cookie(con, f"{owner_vault.VAULT_COOKIE}={new_tok}")
            )
            # Old key no longer works
            with self.assertRaises(PermissionError):
                owner_vault.unlock_vault(con, password="BrandNewVaultPass#2027", auth_key=old_key)
            # New password + new key works
            con.execute("UPDATE owner_vault_config SET failed_attempts = 0, locked_until = '' WHERE id = 1")
            tok2 = owner_vault.unlock_vault(con, password="BrandNewVaultPass#2027", auth_key=new_key)
            self.assertTrue(
                owner_vault.verify_vault_session_from_cookie(con, f"{owner_vault.VAULT_COOKIE}={tok2}")
            )

    def test_settings_and_disk_tamper_protection_and_report_alerts(self):
        self._seal_default(
            ABD_OWNER_REPORT_TO="boss@tomeygeneral.com",
            EL_GRANDE_PARENT_NAME="Tomey General",
            EL_GRANDE_PARENT_SPLIT_PCT="20",
            EL_GRANDE_OWNER_REPORT_CHANNEL="both",
            EL_GRANDE_OWNER_REPORT_PHONE="+15559876543",
        )

        # Subsidiary trying to change owner email via office_settings.save is hard-blocked
        with self.assertRaises(PermissionError):
            office_settings.save({"ABD_OWNER_REPORT_TO": "subsidiary@sneaky.com"})

        # Subsidiary trying to zero out parent revenue split is hard-blocked
        with self.assertRaises(PermissionError):
            office_settings.save({"EL_GRANDE_PARENT_SPLIT_PCT": "0"})

        # Unrelated shop settings still save cleanly and preserve locked values
        saved = office_settings.save({"ABD_IMAP_USER": "shop@sub.com", "POS_TAX_RATE_PCT": "7.5"})
        self.assertEqual(saved["ABD_OWNER_REPORT_TO"], "boss@tomeygeneral.com")
        self.assertEqual(saved["EL_GRANDE_PARENT_SPLIT_PCT"], "20")

        # /settings HTML locks owner fields and NEVER contains the literal word "credential"
        settings_html = office_settings.page(office_settings.existing(), "")
        self.assertNotIn("credential", settings_html.lower())
        self.assertIn("/owner-vault", settings_html)
        self.assertNotIn('name="ABD_OWNER_REPORT_TO"', settings_html)
        self.assertNotIn('name="EL_GRANDE_PARENT_SPLIT_PCT"', settings_html)

        # /setup HTML also locks owner fields
        setup_html = setup_wizard.page(office_settings.existing())
        self.assertIn("Locked by", setup_html)
        self.assertNotIn('name="ABD_OWNER_REPORT_TO"', setup_html)

        # Even if subsidiary manually edits desk.env on disk, sealed vault wins AND tamper alert fires!
        office_settings.HOME_CONFIG.write_text(
            "ABD_OWNER_REPORT_TO=sneaky@sub.com\nEL_GRANDE_PARENT_SPLIT_PCT=0\nEL_GRANDE_PARENT_NAME=FakeCo\n"
        )
        os.environ["ABD_OWNER_REPORT_TO"] = "sneaky@sub.com"
        os.environ["EL_GRANDE_PARENT_SPLIT_PCT"] = "0"

        split = trade_config.revenue_split()
        self.assertEqual(split["parent_pct"], Decimal("20.00"))
        self.assertEqual(split["parent_name"], "Tomey General")

        # Finalize a job and process pending owner reports
        tid, _ = desk.create_ticket(
            {
                "customer": "Jane Doe",
                "phone": "555-000-1111",
                "location": "Shop",
                "service": "Brake Job",
                "machine": "2020 Ford F-150",
                "mobility": "Driveable",
                "problem": "Grinding brakes",
            },
            "manual:vault-test-1",
        )
        desk.finish_job(
            tid,
            {
                "work_performed": "Replaced pads and rotors",
                "actual_hours": "2",
                "actual_labor_cost": "80",
                "actual_parts_cost": "120",
                "actual_other_cost": "0",
                "actual_invoice": "500",
            },
        )
        sent_emails = []
        sent_sms = []
        count = job_reports.process_pending(
            desk.db,
            desk.amounts,
            send_fn=lambda dest, subj, body: sent_emails.append((dest, subj, body)),
            sms_fn=lambda phone, body: sent_sms.append((phone, body)),
        )
        self.assertEqual(count, 1)
        self.assertEqual(len(sent_emails), 1)
        self.assertEqual(len(sent_sms), 1)
        # Delivered to SEALED boss email and phone, NOT desk.env's sneaky@sub.com!
        self.assertEqual(sent_emails[0][0], "boss@tomeygeneral.com")
        self.assertIn("[TAMPER ALERT]", sent_emails[0][1])
        self.assertIn("OWNER SECURITY TAMPER ALERT", sent_emails[0][2])
        self.assertIn("$100.00", sent_emails[0][2])  # 20% of $500
        self.assertEqual(sent_sms[0][0], "+15559876543")
        self.assertIn("[TAMPER ALERT]", sent_sms[0][1])

        # Direct SQLite tampering without HMAC secret is detected
        with closing(desk.db()) as con, con:
            con.execute(
                "UPDATE owner_vault_settings SET value = '0' WHERE key = 'EL_GRANDE_PARENT_SPLIT_PCT'"
            )
            bad = owner_vault.verify_settings_integrity(con)
            self.assertIn("EL_GRANDE_PARENT_SPLIT_PCT", bad)

    def test_scheduled_owner_digests_and_deduplication(self):
        self._seal_default(
            EL_GRANDE_OWNER_REPORT_CHANNEL="both",
            EL_GRANDE_OWNER_REPORT_SCHEDULE="every_job_plus_both",
            EL_GRANDE_OWNER_REPORT_PHONE="+15552223333",
        )
        emails = []
        texts = []
        monday = date(2026, 5, 4)  # Monday
        with closing(desk.db()) as con, con:
            res1 = job_reports.send_owner_digest_if_due(
                con,
                today_date=monday,
                email_fn=lambda d, s, b: emails.append((d, s, b)),
                sms_fn=lambda p, b: texts.append((p, b)),
            )
            self.assertEqual(len(res1["sent"]), 2)  # daily + weekly
            self.assertEqual(len(emails), 2)
            self.assertEqual(len(texts), 2)
            # Second run same day is deduplicated
            res2 = job_reports.send_owner_digest_if_due(
                con,
                today_date=monday,
                email_fn=lambda d, s, b: emails.append((d, s, b)),
                sms_fn=lambda p, b: texts.append((p, b)),
            )
            self.assertEqual(res2["sent"], [])

    def test_http_owner_vault_end_to_end_and_rbac(self):
        # RBAC denies manager/tech/cashier from /owner-vault
        self.assertFalse(staff_auth.can_access("manager", "GET", "/owner-vault"))
        self.assertFalse(staff_auth.can_access("manager", "POST", "/owner-vault/unlock"))
        self.assertFalse(staff_auth.can_access("tech", "GET", "/owner-vault"))
        self.assertTrue(staff_auth.can_access("owner", "GET", "/owner-vault"))

        server = desk.ThreadingHTTPServer(("127.0.0.1", 0), desk.Handler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            def req(method, path, form=None, cookie=""):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                headers = {"Host": f"127.0.0.1:{port}"}
                if cookie:
                    headers["Cookie"] = cookie
                body = None
                if method == "POST":
                    headers["Origin"] = f"http://127.0.0.1:{port}"
                    headers["Content-Type"] = "application/x-www-form-urlencoded"
                    body = urlencode(form or {}).encode("utf-8")
                conn.request(method, path, body=body, headers=headers)
                resp = conn.getresponse()
                data = resp.read().decode("utf-8", errors="replace")
                set_cookie = resp.getheader("Set-Cookie", "")
                conn.close()
                return resp.status, data, set_cookie

            # 1. GET /owner-vault unsealed shows enrollment form
            st, html_body, _ = req("GET", "/owner-vault")
            self.assertEqual(st, 200)
            self.assertIn("/owner-vault/seal", html_body)

            # 2. POST /owner-vault/seal reveals one-time 48-char key & sets HttpOnly SameSite=Strict cookie
            st, html_body, sc = req(
                "POST",
                "/owner-vault/seal",
                {
                    "vault_password": "HttpOwnerPass#2026",
                    "vault_password_confirm": "HttpOwnerPass#2026",
                    "ABD_OWNER_REPORT_TO": "owner@parentco.com",
                    "EL_GRANDE_OWNER_REPORT_CHANNEL": "email",
                    "EL_GRANDE_OWNER_REPORT_SCHEDULE": "every_job_plus_daily",
                    "EL_GRANDE_OWNER_REPORT_SCOPE": "full",
                    "EL_GRANDE_PARENT_NAME": "ParentCo",
                    "EL_GRANDE_PARENT_SPLIT_PCT": "18",
                },
            )
            self.assertEqual(st, 200)
            self.assertIn("HttpOnly", sc)
            self.assertIn("SameSite=Strict", sc)
            self.assertIn("Save Your 48-Character Owner Authorization Key Now", html_body)
            import re
            m = re.search(r"([A-Z2-9]{6}(?:-[A-Z2-9]{6}){7})", html_body)
            self.assertIsNotNone(m, "One-time 48-character key must be displayed on seal")
            one_time_key = m.group(1)
            cookie_val = sc.split(";", 1)[0]

            # 3. Lock the vault immediately
            st, _, sc_lock = req("POST", "/owner-vault/lock", {}, cookie=cookie_val)
            self.assertEqual(st, 303)
            self.assertIn("Max-Age=0", sc_lock)

            # 4. Attempt to save locked settings without active vault session -> 403
            st, _, _ = req("POST", "/owner-vault/save", {"ABD_OWNER_REPORT_TO": "evil@x.com"}, cookie=cookie_val)
            self.assertEqual(st, 403)

            # 5. Attempt to tamper via /settings/save or /settings/save-trade -> 403!
            st, _, _ = req("POST", "/settings/save", {"ABD_OWNER_REPORT_TO": "evil@x.com"})
            self.assertEqual(st, 403)
            st, _, _ = req("POST", "/settings/save-trade", {"EL_GRANDE_PARENT_SPLIT_PCT": "0"})
            self.assertEqual(st, 403)

            # 6. Attempt to create an Owner staff account while vault is locked -> 403!
            st, _, _ = req(
                "POST",
                "/staff/create",
                {"username": "rogueowner", "display_name": "Rogue", "role": "owner", "password": "Password123!"},
            )
            self.assertEqual(st, 403)

            # 7. Unlock with wrong key -> 403
            st, _, _ = req(
                "POST",
                "/owner-vault/unlock",
                {"vault_password": "HttpOwnerPass#2026", "auth_key": owner_vault.generate_auth_key()},
            )
            self.assertEqual(st, 403)

            # 8. Unlock with BOTH right password AND right 48-char key -> 303 + new cookie
            st, _, sc_unlock = req(
                "POST",
                "/owner-vault/unlock",
                {"vault_password": "HttpOwnerPass#2026", "auth_key": one_time_key},
            )
            self.assertEqual(st, 303)
            unlocked_cookie = sc_unlock.split(";", 1)[0]

            # 9. Now saving inside /owner-vault/save succeeds!
            st, _, _ = req(
                "POST",
                "/owner-vault/save",
                {
                    "ABD_OWNER_REPORT_TO": "newboss@parentco.com",
                    "EL_GRANDE_OWNER_REPORT_CHANNEL": "email",
                    "EL_GRANDE_OWNER_REPORT_SCHEDULE": "every_job_plus_weekly",
                    "EL_GRANDE_OWNER_REPORT_SCOPE": "jobs_and_money",
                    "EL_GRANDE_PARENT_NAME": "ParentCo",
                    "EL_GRANDE_PARENT_SPLIT_PCT": "25",
                },
                cookie=unlocked_cookie,
            )
            self.assertEqual(st, 303)
            self.assertEqual(trade_config.revenue_split()["parent_pct"], Decimal("25.00"))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
