import base64
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import auto_reorder
import bank_ledger
import customer_comms
import customer_payments
import desk
import job_reports
import office_settings
import payment_gateways
import pos_store
import stock


def _make_ticket(con, *, customer_email="buyer@example.com", total_cents=12500):
    now = "2026-12-02T12:00:00Z"
    cur = con.execute(
        """INSERT INTO tickets (
            source_id, received_at, customer, customer_email, phone, machine, problem,
            status, bill_total, finalized_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            f"test:{total_cents}:{now}",
            now,
            "Jordan Rivera",
            customer_email,
            "555-0144",
            "2019 Ford F-150",
            "Front brake pad and rotor replacement",
            "completed",
            f"{total_cents / 100:.2f}",
            now,
            now,
        ),
    )
    tid = cur.lastrowid
    return tid


class TestPaymentGateways(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.con = sqlite3.connect(self.db_path)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(desk.SCHEMA + job_reports.DDL + customer_payments.DDL)
        for col in ("customer_email", "quote_sent_at", "invoice_sent_at", "reminder_sent_at"):
            self.con.execute(f"ALTER TABLE tickets ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        bank_ledger.init(self.con)
        pos_store.init(self.con)
        payment_gateways.init(self.con)
        self.con.commit()

    def tearDown(self) -> None:
        self.con.close()
        self.tmp.cleanup()

    def test_host_allowlist_blocks_ssrf_and_insecure_urls(self) -> None:
        with self.assertRaises(ValueError):
            payment_gateways._default_http("GET", "http://127.0.0.1:8080/internal", {}, None)
        with self.assertRaises(ValueError):
            payment_gateways._default_http("GET", "https://evil.example.com/v1/checkout", {}, None)
        with self.assertRaises(ValueError):
            payment_gateways._safe_https_url("javascript:alert(1)")
        with self.assertRaises(ValueError):
            payment_gateways._safe_https_url("http://checkout.stripe.com/pay/cs_123")
        self.assertEqual(
            payment_gateways._safe_https_url("https://checkout.stripe.com/c/pay/cs_test_1"),
            "https://checkout.stripe.com/c/pay/cs_test_1",
        )

    def test_stripe_create_and_idempotent_sync_records_payment(self) -> None:
        tid = _make_ticket(self.con, total_cents=14950)
        self.con.commit()
        calls = []

        def fake_http(method, url, headers, body, timeout=15):
            calls.append((method, url, headers, body))
            if method == "POST" and url == "https://api.stripe.com/v1/checkout/sessions":
                self.assertEqual(headers["Authorization"], "Bearer sk_test_secret_123")
                self.assertIn(b"14950", body)
                return 200, ({
                    "id": "cs_test_999",
                    "url": "https://checkout.stripe.com/c/pay/cs_test_999",
                    "payment_status": "unpaid",
                })
            if method == "GET" and url == "https://api.stripe.com/v1/checkout/sessions/cs_test_999":
                return 200, ({
                    "id": "cs_test_999",
                    "payment_status": "paid",
                    "amount_total": 14950,
                })
            raise AssertionError(f"Unexpected call {method} {url}")

        cfg = {"STRIPE_SECRET_KEY": "sk_test_secret_123"}
        co = payment_gateways.create_ticket_checkout(
            self.con, tid, provider="stripe", settings=cfg, http_fn=fake_http
        )
        self.con.commit()
        self.assertEqual(co["provider"], "stripe")
        self.assertEqual(co["external_id"], "cs_test_999")
        self.assertEqual(co["status"], "pending")
        self.assertEqual(co["amount_cents"], 14950)

        # First sync marks paid and records into customer_payments
        res1 = payment_gateways.sync_pending_checkouts(
            self.con, ticket_id=tid, settings=cfg, http_fn=fake_http
        )
        self.con.commit()
        self.assertEqual(res1["checked"], 1)
        self.assertEqual(res1["paid"], 1)

        bal = customer_payments.balance(self.con, tid)
        self.assertEqual(bal["received"], Decimal("149.50"))
        self.assertEqual(bal["due"], Decimal("0.00"))
        self.assertEqual(self.con.execute("SELECT status FROM tickets WHERE id=?", (tid,)).fetchone()["status"], "paid")

        # Repeat sync must NOT double-credit
        res2 = payment_gateways.sync_pending_checkouts(
            self.con, ticket_id=tid, settings=cfg, http_fn=fake_http
        )
        self.con.commit()
        self.assertEqual(res2["checked"], 0)
        self.assertEqual(res2["paid"], 0)
        bal2 = customer_payments.balance(self.con, tid)
        self.assertEqual(bal2["received"], Decimal("149.50"))

    def test_square_and_paypal_checkout_creation_and_sync(self) -> None:
        tid_sq = _make_ticket(self.con, total_cents=8500)
        tid_pp = _make_ticket(self.con, total_cents=6200)
        self.con.commit()

        def fake_http(method, url, headers, body, timeout=15):
            # Square sandbox
            if url == "https://connect.squareupsandbox.com/v2/online-checkout/payment-links":
                payload = json.loads(body.decode("utf-8"))
                self.assertEqual(payload["quick_pay"]["location_id"], "LOC_TEST_1")
                self.assertEqual(payload["quick_pay"]["price_money"]["amount"], 8500)
                return 200, ({
                    "payment_link": {
                        "id": "sq_link_1",
                        "order_id": "sq_ord_77",
                        "url": "https://square.link/u/test77",
                    }
                })
            if url == "https://connect.squareupsandbox.com/v2/orders/sq_ord_77":
                return 200, ({
                    "order": {"id": "sq_ord_77", "state": "COMPLETED", "tenders": [{"id": "t1"}]}
                })
            # PayPal sandbox
            if url == "https://api-m.sandbox.paypal.com/v1/oauth2/token":
                return 200, ({"access_token": "pp_tok_abc"})
            if url == "https://api-m.sandbox.paypal.com/v2/checkout/orders":
                payload = json.loads(body.decode("utf-8"))
                self.assertEqual(payload["purchase_units"][0]["amount"]["value"], "62.00")
                return 201, ({
                    "id": "PP_ORDER_88",
                    "links": [
                        {"rel": "self", "href": "https://api-m.sandbox.paypal.com/v2/checkout/orders/PP_ORDER_88"},
                        {"rel": "approve", "href": "https://www.sandbox.paypal.com/checkoutnow?token=PP_ORDER_88"},
                    ],
                })
            if url == "https://api-m.sandbox.paypal.com/v2/checkout/orders/PP_ORDER_88":
                return 200, ({"id": "PP_ORDER_88", "status": "COMPLETED"})
            raise AssertionError(f"Unexpected call {method} {url}")

        cfg = {
            "SQUARE_ACCESS_TOKEN": "sq_tok_secret",
            "SQUARE_LOCATION_ID": "LOC_TEST_1",
            "SQUARE_ENV": "sandbox",
            "PAYPAL_CLIENT_ID": "pp_cid_1",
            "PAYPAL_CLIENT_SECRET": "pp_secret_1",
            "PAYPAL_ENV": "sandbox",
        }
        co_sq = payment_gateways.create_ticket_checkout(
            self.con, tid_sq, provider="square", settings=cfg, http_fn=fake_http
        )
        co_pp = payment_gateways.create_ticket_checkout(
            self.con, tid_pp, provider="paypal", settings=cfg, http_fn=fake_http
        )
        self.con.commit()
        self.assertEqual(co_sq["external_id"], "sq_ord_77")
        self.assertEqual(co_pp["external_id"], "PP_ORDER_88")

        sync = payment_gateways.sync_pending_checkouts(self.con, settings=cfg, http_fn=fake_http)
        self.con.commit()
        self.assertEqual(sync["checked"], 2)
        self.assertEqual(sync["paid"], 2)
        self.assertEqual(customer_payments.balance(self.con, tid_sq)["due"], Decimal("0.00"))
        self.assertEqual(customer_payments.balance(self.con, tid_pp)["due"], Decimal("0.00"))


class TestAutoReorderAndPOSHook(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "reorder.db"
        self.con = sqlite3.connect(self.db_path)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(stock.DDL)
        bank_ledger.init(self.con)
        pos_store.init(self.con)
        auto_reorder.init(self.con)
        self.con.commit()

        stock.save_vendor(self.con, {"code": "VEND1", "name": "Apex Auto Supply"})
        stock.save_bin(self.con, {"code": "A1", "site": "Main", "warehouse": "Shop", "location": "Shelf A1"})
        stock.save_item(self.con, {"sku": "BRK-101", "description": "Ceramic Brake Pads", "unit": "box"})
        stock.adjust(self.con, {"request": "11111111111111111111111111111111", "sku": "BRK-101", "bin": "A1", "quantity": "3", "reason": "Opening stock"})
        self.con.commit()

    def tearDown(self) -> None:
        self.con.close()
        self.tmp.cleanup()

    def test_auto_reorder_creates_po_emails_vendor_and_avoids_duplicates(self) -> None:
        with self.assertRaises(ValueError):
            auto_reorder.save_vendor_contact(self.con, {
                "vendor_code": "VEND1",
                "email": "orders@apexauto.example",
                "order_url": "javascript:alert(1)",
            })
        auto_reorder.save_vendor_contact(self.con, {
            "vendor_code": "VEND1",
            "email": "orders@apexauto.example",
            "phone": "555-0199",
            "order_url": "https://portal.apexauto.example/order",
        })
        auto_reorder.save_reorder_rule(self.con, {
            "sku": "BRK-101",
            "vendor_code": "VEND1",
            "min_qty": "2",
            "order_qty": "10",
            "unit_cost": "24.50",
            "auto_create_po": "1",
            "auto_email_vendor": "1",
            "active": "1",
        })
        self.con.commit()

        self.assertEqual(auto_reorder.low_stock_items(self.con), [])

        stock.adjust(self.con, {"request": "22222222222222222222222222222222", "sku": "BRK-101", "bin": "A1", "quantity": "-2", "reason": "Used on job"})
        self.con.commit()

        low = auto_reorder.low_stock_items(self.con)
        self.assertEqual(len(low), 1)
        self.assertEqual(low[0]["sku"], "BRK-101")

        sent_emails = []

        def fake_send(to_addr, subject, body, attachment_path=None, settings=None):
            sent_emails.append((to_addr, subject, body))

        res1 = auto_reorder.run_auto_reorder(
            self.con,
            settings={"EL_GRANDE_SHOP_NAME": "Tomey Shop"},
            send_fn=fake_send,
        )
        self.con.commit()
        self.assertEqual(len(res1["orders_created"]), 1)
        self.assertEqual(len(res1["emailed_orders"]), 1)
        self.assertEqual(sent_emails[0][0], "orders@apexauto.example")
        self.assertIn("BRK-101", sent_emails[0][2])
        self.assertIn("10", sent_emails[0][2])

        po_id = res1["orders_created"][0]
        po_row = self.con.execute("SELECT * FROM purchase_orders WHERE id=?", (po_id,)).fetchone()
        self.assertEqual(po_row["status"], "open")
        log_row = self.con.execute(
            "SELECT * FROM purchase_order_emails WHERE order_id=?", (po_id,)
        ).fetchone()
        self.assertEqual(log_row["vendor_email"], "orders@apexauto.example")

        # Repeat run MUST NOT create a duplicate PO because 10 are now on_order
        res2 = auto_reorder.run_auto_reorder(self.con, send_fn=fake_send)
        self.con.commit()
        self.assertEqual(res2["orders_created"], [])
        self.assertEqual(len(sent_emails), 1)

    def test_pos_sale_triggers_auto_reorder_when_enabled(self) -> None:
        auto_reorder.save_vendor_contact(self.con, {
            "vendor_code": "VEND1",
            "email": "orders@apexauto.example",
        })
        auto_reorder.save_reorder_rule(self.con, {
            "sku": "BRK-101",
            "vendor_code": "VEND1",
            "min_qty": "2",
            "order_qty": "6",
            "unit_cost": "22.00",
            "auto_create_po": "1",
            "auto_email_vendor": "0",
            "active": "1",
        })
        item_id = pos_store.save_catalog_item(self.con, {
            "sku": "BRK-101",
            "name": "Ceramic Brake Pads",
            "price": "59.99",
            "taxable": "0",
            "track_stock": "1",
            "stock_sku": "BRK-101",
            "stock_bin": "A1",
        })
        self.con.commit()

        with mock.patch.dict(os.environ, {"EL_GRANDE_AUTO_ORDER_ENABLED": "1"}, clear=False):
            bundle = pos_store.complete_sale(
                self.con,
                {
                    "items": [{"catalog_id": item_id, "qty": 2}],
                    "payment_method": "cash",
                    "cash_tendered": "120.00",
                },
                settings={"POS_TAX_RATE_PCT": "0"},
            )
            self.con.commit()

        self.assertGreater(bundle["sale"]["id"], 0)
        orders = self.con.execute("SELECT * FROM purchase_orders WHERE status='open'").fetchall()
        self.assertEqual(len(orders), 1)
        lines = self.con.execute(
            "SELECT * FROM purchase_lines WHERE order_id=?", (orders[0]["id"],)
        ).fetchall()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["sku"], "BRK-101")


class TestHTTPIntegrationAndAutoInvoice(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = desk.DB
        self.old_env = office_settings.HOME_CONFIG
        desk.DB = Path(self.tmp.name) / "desk.db"
        office_settings.HOME_CONFIG = Path(self.tmp.name) / "desk.env"
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "ABD_DESK_PASSWORD": "testpass-value",
                "EL_GRANDE_SHOP_NAME": "Tomey Garage",
                "EL_GRANDE_INVOICE_DIR": str(Path(self.tmp.name) / "invoices"),
                "STRIPE_SECRET_KEY": "",
                "SQUARE_ACCESS_TOKEN": "",
                "SQUARE_LOCATION_ID": "",
                "PAYPAL_CLIENT_ID": "",
                "PAYPAL_CLIENT_SECRET": "",
                "EL_GRANDE_AUTO_INVOICE_ENABLED": "0",
                "EL_GRANDE_AUTO_ORDER_ENABLED": "0",
            },
            clear=False,
        )
        self.env_patch.start()
        desk.init()
        self.server = desk.ThreadingHTTPServer(("127.0.0.1", 0), desk.Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.auth = "Basic " + base64.b64encode(b"shop:testpass-value").decode("ascii")

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.env_patch.stop()
        desk.DB = self.old_db
        office_settings.HOME_CONFIG = self.old_env
        self.tmp.cleanup()

    def _req(self, method, path, data=None, json_body=None, with_origin=True):
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {"Authorization": self.auth}
        if with_origin:
            headers["Origin"] = f"http://127.0.0.1:{self.port}"
        body = None
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif data is not None:
            body = urlencode(data).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = Request(url, data=body, headers=headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8", errors="replace"), resp.geturl()
        except HTTPError as err:
            return err.code, err.read().decode("utf-8", errors="replace"), url

    def test_settings_gateways_and_automation_no_secrets_no_credential_word(self) -> None:
        st, _, _ = self._req(
            "POST",
            "/settings/save-gateways",
            data={
                "STRIPE_SECRET_KEY": "sk_test_supersecret_999",
                "SQUARE_ACCESS_TOKEN": "sq_secret_token_888",
                "SQUARE_LOCATION_ID": "L_SHOP_01",
                "SQUARE_ENV": "sandbox",
                "PAYPAL_CLIENT_ID": "pp_cid_777",
                "PAYPAL_CLIENT_SECRET": "pp_secret_666",
                "PAYPAL_ENV": "sandbox",
            },
        )
        self.assertEqual(st, 200)

        st2, _, _ = self._req(
            "POST",
            "/settings/save-automation",
            data={
                "EL_GRANDE_AUTO_INVOICE_ENABLED": "1",
                "EL_GRANDE_AUTO_ORDER_ENABLED": "1",
            },
        )
        self.assertEqual(st2, 200)

        st3, html_page, _ = self._req("GET", "/settings")
        self.assertEqual(st3, 200)
        self.assertNotIn("sk_test_supersecret_999", html_page)
        self.assertNotIn("sq_secret_token_888", html_page)
        self.assertNotIn("pp_secret_666", html_page)
        self.assertNotIn("credential", html_page.lower())
        self.assertIn("Payment Gateways", html_page)
        self.assertIn("Automatic Invoicing", html_page)
        self.assertIn("L_SHOP_01", html_page)
        self.assertIn("pp_cid_777", html_page)

        # Saving gateways with blank secrets preserves existing secrets
        self._req(
            "POST",
            "/settings/save-gateways",
            data={
                "STRIPE_SECRET_KEY": "",
                "SQUARE_ACCESS_TOKEN": "",
                "SQUARE_LOCATION_ID": "L_SHOP_01",
                "SQUARE_ENV": "production",
                "PAYPAL_CLIENT_ID": "pp_cid_777",
                "PAYPAL_CLIENT_SECRET": "",
                "PAYPAL_ENV": "sandbox",
            },
        )
        saved = office_settings.existing()
        self.assertEqual(saved["STRIPE_SECRET_KEY"], "sk_test_supersecret_999")
        self.assertEqual(saved["SQUARE_ACCESS_TOKEN"], "sq_secret_token_888")
        self.assertEqual(saved["PAYPAL_CLIENT_SECRET"], "pp_secret_666")
        self.assertEqual(saved["SQUARE_ENV"], "production")

    def test_reorder_routes_enforce_same_origin_and_run_end_to_end(self) -> None:
        st_block, _, _ = self._req("POST", "/inventory/reorder/run", data={}, with_origin=False)
        self.assertEqual(st_block, 403)

        with desk.db() as con:
            stock.save_vendor(con, {"code": "PARTS1", "name": "Metro Parts"})
            stock.save_bin(con, {"code": "B1", "site": "Main", "warehouse": "Shop", "location": "Bin B1"})
            stock.save_item(con, {"sku": "OIL-5W30", "description": "5W-30 Synthetic Oil", "unit": "qt"})
            stock.adjust(con, {"request": "33333333333333333333333333333333", "sku": "OIL-5W30", "bin": "B1", "quantity": "1", "reason": "Count"})
            con.commit()

        st_v, _, _ = self._req(
            "POST",
            "/inventory/vendors/contact",
            data={"vendor_code": "PARTS1", "email": "desk@metroparts.example", "phone": "555-0100"},
        )
        self.assertEqual(st_v, 200)

        st_r, _, _ = self._req(
            "POST",
            "/inventory/reorder/save",
            data={
                "sku": "OIL-5W30",
                "vendor_code": "PARTS1",
                "min_qty": "4",
                "order_qty": "12",
                "unit_cost": "6.50",
                "auto_create_po": "1",
                "auto_email_vendor": "0",
                "active": "1",
            },
        )
        self.assertEqual(st_r, 200)

        st_page, body, _ = self._req("GET", "/inventory/reorder")
        self.assertEqual(st_page, 200)
        self.assertIn("OIL-5W30", body)
        self.assertIn("Metro Parts", body)

        st_run, run_body, _ = self._req("POST", "/inventory/reorder/run", data={})
        self.assertEqual(st_run, 200)
        self.assertIn("Auto-reorder checked low stock and created purchase order(s).", run_body)

        with desk.db() as con:
            po = con.execute("SELECT id FROM purchase_orders ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIsNotNone(po)

        emailed = []

        def fake_send(to_addr, subject, body_txt, attachment_path=None, settings=None):
            emailed.append((to_addr, subject, body_txt))

        with mock.patch.object(customer_comms, "send_customer_email", side_effect=fake_send):
            st_em, po_html, _ = self._req(
                "POST",
                f"/purchases/{po['id']}/email-vendor",
                data={"vendor_email": "desk@metroparts.example"},
            )
        self.assertEqual(st_em, 200)
        self.assertEqual(len(emailed), 1)
        self.assertEqual(emailed[0][0], "desk@metroparts.example")
        self.assertIn("OIL-5W30", emailed[0][2])
        self.assertIn("desk@metroparts.example", po_html)

    def test_finish_job_auto_creates_paylink_and_auto_emails_invoice(self) -> None:
        tid, _ = desk.create_ticket(
            {
                "customer": "Alex Morgan",
                "customer_email": "alex@example.com",
                "phone": "555-0123",
                "machine": "2020 Honda Civic",
                "problem": "Alternator replacement",
            },
            "manual:auto-inv-test",
        )
        office_settings.save({
            "STRIPE_SECRET_KEY": "sk_test_live_flow",
            "EL_GRANDE_AUTO_INVOICE_ENABLED": "1",
        })

        def fake_http(method, url, headers, body, timeout=15):
            if url == "https://api.stripe.com/v1/checkout/sessions":
                return 200, ({
                    "id": "cs_auto_1",
                    "url": "https://checkout.stripe.com/c/pay/cs_auto_1",
                    "payment_status": "unpaid",
                })
            raise AssertionError(f"Unexpected call {url}")

        sent_invoices = []

        def fake_send(to_addr, subject, body_txt, attachment_path=None, settings=None):
            sent_invoices.append((to_addr, subject, body_txt, attachment_path))

        with mock.patch.object(payment_gateways, "_default_http", side_effect=fake_http), \
             mock.patch.object(customer_comms, "send_customer_email", side_effect=fake_send):
            desk.finish_job(
                tid,
                {
                    "work_performed": "Replaced alternator and tested charging at 14.2V.",
                    "started_at": "",
                    "finished_at": "",
                    "actual_hours": "2",
                    "actual_labor_cost": "60",
                    "actual_parts_cost": "140",
                    "actual_other_cost": "0",
                    "actual_invoice": "300.00",
                    "customer_email": "alex.updated@example.com",
                    "auto_email_invoice": "1",
                },
            )

        self.assertEqual(len(sent_invoices), 1)
        to_addr, subj, body_txt, pdf_path = sent_invoices[0]
        self.assertEqual(to_addr, "alex.updated@example.com")
        self.assertIn("Invoice", subj)
        self.assertIn("https://checkout.stripe.com/c/pay/cs_auto_1", body_txt)
        self.assertTrue(Path(pdf_path).exists())

        st, ticket_html, _ = self._req("GET", f"/ticket/{tid}")
        self.assertEqual(st, 200)
        self.assertIn("https://checkout.stripe.com/c/pay/cs_auto_1", ticket_html)
        self.assertIn("Check Paid Status", ticket_html)

    def test_finish_job_never_fails_when_smtp_is_offline(self) -> None:
        tid, _ = desk.create_ticket(
            {
                "customer": "Sam Taylor",
                "customer_email": "sam@example.com",
                "phone": "555-0188",
                "machine": "2018 Toyota Camry",
                "problem": "Oil change",
            },
            "manual:offline-smtp-test",
        )
        office_settings.save({"EL_GRANDE_AUTO_INVOICE_ENABLED": "1"})

        with mock.patch.object(
            customer_comms, "send_customer_email", side_effect=OSError("SMTP offline")
        ):
            desk.finish_job(
                tid,
                {
                    "work_performed": "Changed oil and filter.",
                    "started_at": "",
                    "finished_at": "",
                    "actual_hours": "1",
                    "actual_labor_cost": "20",
                    "actual_parts_cost": "25",
                    "actual_other_cost": "0",
                    "actual_invoice": "75.00",
                    "auto_email_invoice": "1",
                },
            )
        with desk.db() as con:
            row = con.execute("SELECT status FROM tickets WHERE id=?", (tid,)).fetchone()
        self.assertEqual(row["status"], "completed")

    def test_pos_api_payment_link_endpoint(self) -> None:
        office_settings.save({"STRIPE_SECRET_KEY": "sk_test_pos_1"})
        with desk.db() as con:
            pid = pos_store.save_catalog_item(con, {"sku": "WIPER-1", "name": "Wiper Blade", "price": "19.99", "taxable": "0"})
            bundle = pos_store.complete_sale(
                con,
                {"items": [{"catalog_id": pid, "qty": 1}], "payment_method": "card"},
                settings={"POS_TAX_RATE_PCT": "0"},
            )
            sale = bundle["sale"]
            con.commit()

        def fake_http(method, url, headers, body, timeout=15):
            if url == "https://api.stripe.com/v1/checkout/sessions":
                return 200, ({
                    "id": "cs_pos_77",
                    "url": "https://checkout.stripe.com/c/pay/cs_pos_77",
                    "payment_status": "unpaid",
                })
            raise AssertionError(f"Unexpected call {url}")

        with mock.patch.object(payment_gateways, "_default_http", side_effect=fake_http):
            st, raw, _ = self._req(
                "POST",
                "/pos/api/payment-link",
                json_body={"sale_id": sale["id"], "provider": "stripe"},
            )
        self.assertEqual(st, 200)
        payload = json.loads(raw)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["provider"], "stripe")
        self.assertEqual(payload["checkout_url"], "https://checkout.stripe.com/c/pay/cs_pos_77")



    def test_sms_phone_validation_and_host_allowlist(self) -> None:
        self.assertEqual(customer_comms.normalize_phone_e164("(231) 555-0144"), "+12315550144")
        self.assertEqual(customer_comms.normalize_phone_e164("1-231-555-0144"), "+12315550144")
        self.assertEqual(customer_comms.normalize_phone_e164("+442079460958"), "+442079460958")
        with self.assertRaises(ValueError):
            customer_comms.normalize_phone_e164("911")
        with self.assertRaises(ValueError):
            customer_comms.normalize_phone_e164("2315550144\r\nInjected")
        with self.assertRaises(ValueError):
            customer_comms._twilio_http("https://evil.example.com/Messages.json", {}, b"")
        with self.assertRaises(ValueError):
            customer_comms._twilio_http("http://api.twilio.com/2010-04-01/Accounts/AC1/Messages.json", {}, b"")
        with self.assertRaises(ValueError):
            customer_comms.send_customer_sms(
                "(231) 555-0144",
                "Test invoice",
                settings={
                    "TWILIO_ACCOUNT_SID": "INVALID_SID",
                    "TWILIO_AUTH_TOKEN": "tok_secret",
                    "TWILIO_FROM_NUMBER": "+12315550100",
                },
            )

    def test_finish_job_auto_texts_invoice_when_no_email_on_ticket(self) -> None:
        sid = "AC" + "a1b2c3d4" * 4
        tid, _ = desk.create_ticket(
            {
                "customer": "Chris Walkin",
                "phone": "(231) 555-0144",
                "machine": "2017 Chevy Silverado",
                "problem": "Starter replacement",
            },
            "manual:sms-fallback-test",
        )
        office_settings.save({
            "STRIPE_SECRET_KEY": "sk_test_sms_pay",
            "EL_GRANDE_AUTO_INVOICE_ENABLED": "1",
            "TWILIO_ACCOUNT_SID": sid,
            "TWILIO_AUTH_TOKEN": "twilio_secret_token_xyz",
            "TWILIO_FROM_NUMBER": "+12315550100",
        })

        def fake_stripe(method, url, headers, body, timeout=15):
            if url == "https://api.stripe.com/v1/checkout/sessions":
                return 200, {
                    "id": "cs_sms_1",
                    "url": "https://checkout.stripe.com/c/pay/cs_sms_1",
                    "payment_status": "unpaid",
                }
            raise AssertionError(f"Unexpected Stripe call {url}")

        sms_calls = []

        def fake_twilio(url, headers, form_bytes, timeout=15):
            self.assertEqual(url, f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json")
            self.assertTrue(headers["Authorization"].startswith("Basic "))
            sms_calls.append(form_bytes.decode("utf-8"))
            return 201, {"sid": "SM_TEST_123"}

        with mock.patch.object(payment_gateways, "_default_http", side_effect=fake_stripe),              mock.patch.object(customer_comms, "_twilio_http", side_effect=fake_twilio):
            desk.finish_job(
                tid,
                {
                    "work_performed": "Installed new starter and tested crank.",
                    "started_at": "",
                    "finished_at": "",
                    "actual_hours": "1.5",
                    "actual_labor_cost": "50",
                    "actual_parts_cost": "120",
                    "actual_other_cost": "0",
                    "actual_invoice": "245.00",
                },
            )

        self.assertEqual(len(sms_calls), 1)
        self.assertIn("To=%2B12315550144", sms_calls[0])
        self.assertIn("From=%2B12315550100", sms_calls[0])
        self.assertIn("245.00", sms_calls[0])
        self.assertIn("checkout.stripe.com", sms_calls[0])

        with desk.db() as con:
            row = con.execute("SELECT status, invoice_sms_sent_at FROM tickets WHERE id=?", (tid,)).fetchone()
        self.assertEqual(row["status"], "invoiced")
        self.assertTrue(bool(row["invoice_sms_sent_at"]))

        # Ticket page displays SMS timestamp and manual text-invoice / text-reminder forms
        st, ticket_html, _ = self._req("GET", f"/ticket/{tid}")
        self.assertEqual(st, 200)
        self.assertIn("Invoice texted:", ticket_html)
        self.assertIn(f"/ticket/{tid}/text-invoice", ticket_html)
        self.assertIn(f"/ticket/{tid}/text-reminder", ticket_html)
        self.assertNotIn("twilio_secret_token_xyz", ticket_html)

        # Manual text-reminder route works end-to-end
        with mock.patch.object(customer_comms, "_twilio_http", side_effect=fake_twilio):
            st_rem, rem_html, _ = self._req(
                "POST",
                f"/ticket/{tid}/text-reminder",
                data={"customer_phone": "(231) 555-0144"},
            )
        self.assertEqual(st_rem, 200)
        self.assertIn("Payment reminder texted to the customer.", rem_html)
        self.assertEqual(len(sms_calls), 2)

    def test_finish_job_never_fails_when_twilio_is_offline(self) -> None:
        sid = "AC" + "b2c3d4e5" * 4
        tid, _ = desk.create_ticket(
            {
                "customer": "Pat NoEmail",
                "phone": "(231) 555-0190",
                "machine": "2016 GMC Sierra",
                "problem": "Battery replacement",
            },
            "manual:offline-sms-test",
        )
        office_settings.save({
            "EL_GRANDE_AUTO_INVOICE_ENABLED": "1",
            "TWILIO_ACCOUNT_SID": sid,
            "TWILIO_AUTH_TOKEN": "tok_offline",
            "TWILIO_FROM_NUMBER": "+12315550100",
        })
        with mock.patch.object(
            customer_comms, "_twilio_http", side_effect=OSError("Twilio unreachable")
        ):
            desk.finish_job(
                tid,
                {
                    "work_performed": "Replaced battery.",
                    "started_at": "",
                    "finished_at": "",
                    "actual_hours": "0.5",
                    "actual_labor_cost": "15",
                    "actual_parts_cost": "140",
                    "actual_other_cost": "0",
                    "actual_invoice": "195.00",
                },
            )
        with desk.db() as con:
            row = con.execute("SELECT status FROM tickets WHERE id=?", (tid,)).fetchone()
        self.assertEqual(row["status"], "completed")


if __name__ == "__main__":
    unittest.main()
