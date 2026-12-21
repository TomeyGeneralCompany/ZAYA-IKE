import base64
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import zipfile
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

import accountant_export
import auto_reminders
import bank_ledger
import customer_comms
import customer_payments
import desk
import job_calendar
import office_settings
import payment_gateways
import quote_approvals
import recurring_plans
import staff_auth


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class TestEnterpriseModulesUnit(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = desk.DB
        self.old_cfg = office_settings.HOME_CONFIG
        desk.DB = Path(self.tmp.name) / "unit.db"
        office_settings.HOME_CONFIG = Path(self.tmp.name) / "desk.env"
        desk.init()
        self.con = desk.db()

    def tearDown(self) -> None:
        self.con.close()
        desk.DB = self.old_db
        office_settings.HOME_CONFIG = self.old_cfg
        self.tmp.cleanup()

    def test_staff_password_hashing_and_last_owner_protection(self) -> None:
        with self.assertRaises(ValueError):
            staff_auth.create_user(self.con, username="boss", display_name="Boss", role="owner", password="short")
        uid = staff_auth.create_user(self.con, username="boss", display_name="Shop Boss", role="owner", password="StrongPassword123!")
        self.con.commit()
        row = self.con.execute("SELECT password_hash FROM staff_users WHERE id=?", (uid,)).fetchone()
        self.assertTrue(row["password_hash"].startswith("scrypt$"))
        self.assertNotIn("StrongPassword123!", row["password_hash"])
        self.assertIsNotNone(staff_auth.authenticate_credentials(self.con, "boss", "StrongPassword123!"))
        self.assertIsNone(staff_auth.authenticate_credentials(self.con, "boss", "WrongPass999!"))
        # Cannot demote or disable the last active Owner
        with self.assertRaises(ValueError):
            staff_auth.update_user(self.con, uid, role="cashier")
        with self.assertRaises(ValueError):
            staff_auth.update_user(self.con, uid, active=0)

    def test_auto_reminders_appointments_and_overdue_dedup(self) -> None:
        today = date(2026, 12, 2)
        tomorrow = (today + timedelta(days=1)).isoformat()

        # Two appointments tomorrow: one with email, one phone-only
        tid1, _ = desk.create_ticket({"customer": "Email Cust", "customer_email": "em@example.com", "phone": "(231) 555-0101", "problem": "Tune up"}, "m:r1")
        tid2, _ = desk.create_ticket({"customer": "SMS Cust", "phone": "(231) 555-0102", "problem": "Brake check"}, "m:r2")
        with desk.db() as con:
            con.execute("INSERT INTO job_appointments (ticket_id, appointment_date, appointment_time) VALUES (?,?,?)", (tid1, tomorrow, "09:00"))
            con.execute("INSERT INTO job_appointments (ticket_id, appointment_date, appointment_time) VALUES (?,?,?)", (tid2, tomorrow, "11:30"))
            con.commit()

        emails, texts = [], []
        def fake_email(to_addr, subj, body, attachment_path=None, settings=None):
            emails.append((to_addr, subj, body))
        def fake_sms(to_phone, body, settings=None, http_fn=None):
            texts.append((to_phone, body))

        with desk.db() as con:
            res1 = auto_reminders.run_appointment_reminders(con, today_date=today, email_fn=fake_email, sms_fn=fake_sms)
            con.commit()
        self.assertEqual(len(res1["sent"]), 2)
        self.assertEqual(len(emails), 1)
        self.assertEqual(emails[0][0], "em@example.com")
        self.assertEqual(len(texts), 1)
        self.assertEqual(texts[0][0], "+12315550102")

        # Repeat run MUST NOT double-send
        with desk.db() as con:
            res2 = auto_reminders.run_appointment_reminders(con, today_date=today, email_fn=fake_email, sms_fn=fake_sms)
            con.commit()
        self.assertEqual(res2["sent"], [])

        # Overdue finalized unpaid invoice (10 days old -> triggers 7d milestone, then at 15 days triggers 14d)
        tid3, _ = desk.create_ticket({"customer": "Late Payer", "phone": "(231) 555-0199", "problem": "Engine repair"}, "m:r3")
        ten_days_ago = (today - timedelta(days=10)).isoformat() + "T12:00:00Z"
        with desk.db() as con:
            con.execute("UPDATE tickets SET bill_total='250.00', finalized_at=?, status='invoiced' WHERE id=?", (ten_days_ago, tid3))
            con.commit()

        with desk.db() as con:
            o1 = auto_reminders.run_overdue_invoice_reminders(con, today_date=today, email_fn=fake_email, sms_fn=fake_sms)
            con.commit()
        self.assertEqual(len(o1["sent"]), 1)
        self.assertEqual(o1["sent"][0]["milestone"], "overdue_7d")
        self.assertEqual(o1["sent"][0]["channel"], "sms")

        # Same day repeat -> zero duplicates
        with desk.db() as con:
            o2 = auto_reminders.run_overdue_invoice_reminders(con, today_date=today, email_fn=fake_email, sms_fn=fake_sms)
            con.commit()
        self.assertEqual(o2["sent"], [])

        # Five days later (age 15d) -> triggers overdue_14d
        with desk.db() as con:
            o3 = auto_reminders.run_overdue_invoice_reminders(con, today_date=today + timedelta(days=5), email_fn=fake_email, sms_fn=fake_sms)
            con.commit()
        self.assertEqual(len(o3["sent"]), 1)
        self.assertEqual(o3["sent"][0]["milestone"], "overdue_14d")

    def test_recurring_date_math_and_idempotent_run(self) -> None:
        self.assertEqual(recurring_plans.advance_date(date(2026, 1, 31), "monthly"), date(2026, 2, 28))
        self.assertEqual(recurring_plans.advance_date(date(2026, 1, 15), "quarterly"), date(2026, 4, 15))
        pid = recurring_plans.save_plan(self.con, {
            "plan_name": "Monthly Commercial Fleet PM",
            "customer": "Northwood Lawn",
            "customer_email": "ops@northwood.example",
            "phone": "(231) 555-0155",
            "frequency": "monthly",
            "next_run_date": "2026-12-01",
            "appointment_time": "08:30",
            "labor_hours": "2",
            "labor_rate": "95",
        })
        self.con.commit()

        r1 = recurring_plans.run_due_plans(self.con, today_date=date(2026, 12, 2))
        self.con.commit()
        self.assertEqual(len(r1["created"]), 1)
        tid = r1["created"][0]["ticket_id"]
        trow = self.con.execute("SELECT status, customer FROM tickets WHERE id=?", (tid,)).fetchone()
        self.assertEqual(trow["status"], "approved")
        self.assertEqual(trow["customer"], "Northwood Lawn")
        appt = self.con.execute("SELECT appointment_date, appointment_time FROM job_appointments WHERE ticket_id=?", (tid,)).fetchone()
        self.assertEqual(appt["appointment_date"], "2026-12-01")
        self.assertEqual(appt["appointment_time"], "08:30")

        # Next run date advanced to 2027-01-01; running again today creates zero duplicates
        prow = self.con.execute("SELECT next_run_date FROM recurring_plans WHERE id=?", (pid,)).fetchone()
        self.assertEqual(prow["next_run_date"], "2027-01-01")
        r2 = recurring_plans.run_due_plans(self.con, today_date=date(2026, 12, 2))
        self.assertEqual(r2["created"], [])


class TestEnterpriseHTTPIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = desk.DB
        self.old_cfg = office_settings.HOME_CONFIG
        desk.DB = Path(self.tmp.name) / "http.db"
        office_settings.HOME_CONFIG = Path(self.tmp.name) / "desk.env"
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "ABD_DESK_PASSWORD": "",
                "EL_GRANDE_SHOP_NAME": "Tomey General Shop",
                "EL_GRANDE_INVOICE_DIR": str(Path(self.tmp.name) / "invoices"),
            },
            clear=False,
        )
        self.env_patch.start()
        desk.init()
        self.server = desk.ThreadingHTTPServer(("127.0.0.1", 0), desk.Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.opener = build_opener(_NoRedirect())

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.env_patch.stop()
        desk.DB = self.old_db
        office_settings.HOME_CONFIG = self.old_cfg
        self.tmp.cleanup()

    def _req(self, method, path, data=None, *, cookie=None, basic=None, with_origin=True, follow=False):
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {"Accept": "text/html"}
        if cookie:
            headers["Cookie"] = cookie
        if basic:
            headers["Authorization"] = "Basic " + base64.b64encode(basic.encode("utf-8")).decode("ascii")
        if with_origin:
            headers["Origin"] = f"http://127.0.0.1:{self.port}"
        body = urlencode(data).encode("utf-8") if data is not None else None
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = Request(url, data=body, headers=headers, method=method)
        try:
            resp = (urlopen(req, timeout=5) if follow else self.opener.open(req, timeout=5))
            with resp:
                return resp.status, resp.read(), dict(resp.headers.items())
        except HTTPError as err:
            return err.code, err.read(), dict(err.headers.items())

    def test_multi_user_rbac_sessions_and_public_quote_approval(self) -> None:
        # 1. Create an open ticket with quote numbers BEFORE enabling staff accounts
        tid, _ = desk.create_ticket(
            {
                "customer": "Taylor Jenkins",
                "customer_email": "taylor@example.com",
                "phone": "(231) 555-0177",
                "machine": "2021 Kubota Tractor",
                "problem": "Hydraulic hose replacement",
            },
            "manual:qa-1",
        )
        desk.update_ticket(tid, {"labor_hours": "2", "labor_rate": "100", "parts_charge": "85", "parts_cost": "42", "notes": "Internal cost note"})

        # Generate customer quote approval link
        st_qa, _, _ = self._req("POST", f"/ticket/{tid}/approval-link", data={})
        self.assertEqual(st_qa, 303)
        with desk.db() as con:
            qa = quote_approvals.latest_for_ticket(con, tid)
        self.assertIsNotNone(qa)
        token = qa["token"]

        # 2. Create Owner + Cashier + Tech staff accounts (now RBAC + login is enforced!)
        st_c1, _, _ = self._req("POST", "/staff/create", data={
            "username": "isaiz", "display_name": "Isaiz Tomey", "role": "owner", "password": "OwnerPassword123!"
        })
        self.assertEqual(st_c1, 303)

        # Unauthenticated GET / now redirects to /login!
        st_anon, _, hdr_anon = self._req("GET", "/")
        self.assertEqual(st_anon, 303)
        self.assertIn("/login", hdr_anon.get("Location", ""))

        # Sign in as Owner via /login -> receive HttpOnly session cookie
        st_login, _, hdr_login = self._req("POST", "/login", data={"username": "isaiz", "password": "OwnerPassword123!"})
        self.assertEqual(st_login, 303)
        set_cookie = hdr_login.get("Set-Cookie", "")
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        owner_cookie = set_cookie.split(";", 1)[0]

        # Owner creates cashier and tech accounts
        st_c2, _, _ = self._req("POST", "/staff/create", data={
            "username": "jamie", "display_name": "Jamie Cash", "role": "cashier", "password": "CashierPassword123!"
        }, cookie=owner_cookie)
        self.assertEqual(st_c2, 303)
        st_c3, _, _ = self._req("POST", "/staff/create", data={
            "username": "mike", "display_name": "Mike Tech", "role": "tech", "password": "TechPassword123!"
        }, cookie=owner_cookie)
        self.assertEqual(st_c3, 303)

        # Cashier RBAC checks: CAN open /pos, DENIED on /bank, /settings, /staff, /reports/accountant
        self.assertEqual(self._req("GET", "/pos", basic="jamie:CashierPassword123!")[0], 200)
        self.assertEqual(self._req("GET", "/bank", basic="jamie:CashierPassword123!")[0], 403)
        self.assertEqual(self._req("GET", "/settings", basic="jamie:CashierPassword123!")[0], 403)
        self.assertEqual(self._req("GET", "/staff", basic="jamie:CashierPassword123!")[0], 403)
        self.assertEqual(self._req("GET", "/reports/accountant", basic="jamie:CashierPassword123!")[0], 403)

        # Tech RBAC checks: CAN view ticket, DENIED on /bank, /settings, /staff, /reports/accountant
        self.assertEqual(self._req("GET", f"/ticket/{tid}", basic="mike:TechPassword123!")[0], 200)
        self.assertEqual(self._req("GET", "/bank", basic="mike:TechPassword123!")[0], 403)
        self.assertEqual(self._req("GET", "/staff", basic="mike:TechPassword123!")[0], 403)
        self.assertEqual(self._req("GET", "/reports/accountant", basic="mike:TechPassword123!")[0], 403)

        # Owner CAN view /staff and audit log
        st_staff, staff_body, _ = self._req("GET", "/staff", cookie=owner_cookie)
        self.assertEqual(st_staff, 200)
        self.assertIn(b"staff_created", staff_body)
        self.assertNotIn(b"OwnerPassword123!", staff_body)

        # 3. Customer public quote approval works WITHOUT any login even while RBAC is active!
        st_pub, pub_body, _ = self._req("GET", f"/approve/{token}")
        self.assertEqual(st_pub, 200)
        self.assertIn(b"285.00", pub_body)
        self.assertIn(b"2021 Kubota Tractor", pub_body)
        # Never leaks internal shop notes or parts purchase cost!
        self.assertNotIn(b"Internal cost note", pub_body)

        # Submit e-signature approval
        st_sign, _, _ = self._req("POST", f"/approve/{token}", data={
            "decision": "approve",
            "signed_name": "Taylor Jenkins",
            "customer_notes": "Please go ahead today",
        })
        self.assertEqual(st_sign, 303)

        # Ticket status flipped to approved & second approval rejected cleanly
        with desk.db() as con:
            t_after = con.execute("SELECT status FROM tickets WHERE id=?", (tid,)).fetchone()
        self.assertEqual(t_after["status"], "approved")
        st_dup, dup_body, _ = self._req("POST", f"/approve/{token}", data={"decision": "approve", "signed_name": "Taylor Jenkins"})
        self.assertEqual(st_dup, 400)
        self.assertIn(b"already been approved", dup_body)

        # Logout destroys session cleanly
        self._req("POST", "/logout", cookie=owner_cookie)
        st_after_out, _, _ = self._req("GET", "/staff", cookie=owner_cookie)
        self.assertEqual(st_after_out, 303)

    def test_quickbooks_csv_iif_and_zip_exports_with_formula_protection(self) -> None:
        tid, _ = desk.create_ticket(
            {"customer": "=HYPERLINK(\"http://bad\")", "phone": "(231) 555-0122", "problem": "Welding"},
            "manual:qb-1",
        )
        desk.finish_job(
            tid,
            {
                "work_performed": "Welded frame",
                "started_at": "",
                "finished_at": "",
                "actual_hours": "2",
                "actual_labor_cost": "40",
                "actual_parts_cost": "30",
                "actual_other_cost": "0",
                "actual_invoice": "220.00",
                "amount_received": "220.00",
                "method": "card",
                "paid_on": date.today().isoformat(),
            },
        )
        yr = date.today().year
        st_csv, csv_raw, _ = self._req("GET", f"/reports/quickbooks.csv?year={yr}")
        self.assertEqual(st_csv, 200)
        csv_txt = csv_raw.decode("utf-8")
        self.assertIn("Date,Description,Credit,Debit", csv_txt)
        self.assertIn("220.00", csv_txt)

        st_iif, iif_raw, _ = self._req("GET", f"/reports/quickbooks.iif?year={yr}")
        self.assertEqual(st_iif, 200)
        iif_txt = iif_raw.decode("utf-8")
        self.assertIn("!TRNS\tTRNSTYPE\tDATE\tACCNT", iif_txt)
        self.assertIn("TRNS\tDEPOSIT\t", iif_txt)
        self.assertIn("SPL\tDEPOSIT\t", iif_txt)
        self.assertIn("ENDTRNS", iif_txt)
        # Formula neutralized with leading apostrophe
        self.assertIn("'=HYPERLINK", iif_txt)

        st_zip, zip_raw, _ = self._req("GET", f"/reports/accountant.zip?year={yr}")
        self.assertEqual(st_zip, 200)
        with zipfile.ZipFile(io.BytesIO(zip_raw)) as zf:
            names = set(zf.namelist())
        self.assertIn(f"quickbooks-online-{yr}.csv", names)
        self.assertIn(f"quickbooks-desktop-{yr}.iif", names)

        # Settings page remains free of the word "credential"
        st_set, set_raw, _ = self._req("GET", "/settings")
        self.assertEqual(st_set, 200)
        self.assertNotIn(b"credential", set_raw.lower())


if __name__ == "__main__":
    unittest.main()
