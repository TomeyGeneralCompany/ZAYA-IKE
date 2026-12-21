"""Copyright (c) 2026 Tomey General Company, LLC. All rights reserved.

Comprehensive offline unit and HTTP integration tests for El Grande's
native Point of Sale (POS) register, inventory sync, cashbook postings,
shifts, refunds, receipts, and settings.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import bank_ledger
import desk
import office_settings
import pos_receipt
import pos_store
import pos_ui
import stock


class PosEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "pos_test.db"
        self.con = sqlite3.connect(self.db_path)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys=ON")
        self.con.executescript(stock.DDL)
        bank_ledger.init(self.con)
        pos_store.init(self.con)

    def tearDown(self) -> None:
        self.con.close()
        self._tmp.cleanup()

    def _seed_stock(self, sku="OIL-5W30", desc="5W-30 Motor Oil", qty_units=10):
        stock.save_item(self.con, {"sku": sku, "description": desc, "unit": "qt"})
        stock.save_bin(self.con, {"code": "SHOP-A1", "site": "Manistee", "warehouse": "Main", "location": "A1"})
        stock.add_movement(self.con, sku, "SHOP-A1", qty_units * stock.QTY_SCALE, "adjustment", "Initial stock")

    def test_catalog_barcode_lookup_and_stock_sync(self) -> None:
        self._seed_stock("FILT-10", "Oil Filter 10", qty_units=5)
        synced = pos_store.sync_from_stock(self.con)
        self.assertEqual(synced, 1)
        # Re-syncing is idempotent
        self.assertEqual(pos_store.sync_from_stock(self.con), 0)

        cid = pos_store.save_catalog_item(self.con, {
            "sku": "SPARK-1",
            "barcode": "012345678905",
            "name": "Spark Plug",
            "category": "Parts",
            "price": "8.50",
            "cost": "4.00",
            "taxable": "1",
            "deposit": "0.00",
        })
        self.assertGreater(cid, 0)
        found = pos_store.lookup_barcode(self.con, "012345678905")
        self.assertIsNotNone(found)
        self.assertEqual(found["sku"], "SPARK-1")
        self.assertEqual(found["price_cents"], 850)

        # Duplicate barcode on a different SKU is rejected
        with self.assertRaises(ValueError):
            pos_store.save_catalog_item(self.con, {
                "sku": "SPARK-2",
                "barcode": "012345678905",
                "name": "Duplicate Plug",
                "price": "9.00",
            })

    def test_sale_deducts_stock_posts_cashbook_and_refund_reverses_both(self) -> None:
        self._seed_stock("OIL-5W30", "5W-30 Motor Oil", qty_units=10)
        cid = pos_store.save_catalog_item(self.con, {
            "sku": "OIL-5W30",
            "barcode": "990011223344",
            "name": "5W-30 Motor Oil",
            "category": "Fluids",
            "price": "10.00",
            "taxable": "1",
            "deposit": "0.50",
            "track_stock": "1",
            "stock_sku": "OIL-5W30",
            "stock_bin": "SHOP-A1",
        })

        shift_id = pos_store.open_shift(self.con, cashier="Matt", opening_cash="100.00")
        self.assertGreater(shift_id, 0)

        # Buy 2 quarts ($20.00 subtotal + $1.20 6% tax + $1.00 deposits = $22.20), pay $25.00 cash
        bundle = pos_store.complete_sale(
            self.con,
            {
                "items": [{"catalog_id": cid, "qty": 2}],
                "customer_name": "Jane Doe",
                "payment_method": "cash",
                "cash_tendered": "25.00",
            },
            settings={"POS_TAX_RATE_PCT": "6.0"},
        )
        sale = bundle["sale"]
        self.assertEqual(sale["subtotal_cents"], 2000)
        self.assertEqual(sale["tax_cents"], 120)
        self.assertEqual(sale["deposit_cents"], 100)
        self.assertEqual(sale["total_cents"], 2220)
        self.assertEqual(sale["change_due_cents"], 280)

        # Verify warehouse stock dropped from 10 -> 8
        bal = self.con.execute(
            "SELECT quantity FROM stock_balances WHERE sku='OIL-5W30' AND bin='SHOP-A1'"
        ).fetchone()
        self.assertEqual(bal["quantity"], 8 * stock.QTY_SCALE)

        # Verify Cashbook Cash account received exact net cash ($22.20)
        cash_bal = bank_ledger.cash_accounts(self.con)[0]["balance_cents"]
        self.assertEqual(cash_bal, 2220)

        # Record a $15.00 cash payout to a parts courier
        pos_store.record_cash_payout(self.con, {
            "kind": "payout",
            "payee": "Parts Courier",
            "invoice_ref": "INV-99",
            "amount": "15.00",
        })
        cash_bal_after_payout = bank_ledger.cash_accounts(self.con)[0]["balance_cents"]
        self.assertEqual(cash_bal_after_payout, 2220 - 1500)

        # Shift expected cash = $100 opening + $22.20 net cash sales - $15.00 payout = $107.20
        summary = pos_store.shift_summary(self.con, shift_id)
        self.assertEqual(summary["expected_cash_cents"], 10720)

        # Close shift counting $106.20 -> -$1.00 variance
        closed = pos_store.close_shift(self.con, shift_id, counted_cash="106.20", notes="Short $1")
        self.assertEqual(closed["shift"]["status"], "closed")
        self.assertEqual(closed["shift"]["variance_cents"], -100)

        # Refund the sale -> stock returns to 10, cashbook Cash drops by $22.20
        refunded = pos_store.refund_sale(self.con, sale["id"], reason="Wrong viscosity")
        self.assertEqual(refunded["sale"]["status"], "refunded")
        bal_after_ref = self.con.execute(
            "SELECT quantity FROM stock_balances WHERE sku='OIL-5W30' AND bin='SHOP-A1'"
        ).fetchone()
        self.assertEqual(bal_after_ref["quantity"], 10 * stock.QTY_SCALE)
        cash_bal_after_ref = bank_ledger.cash_accounts(self.con)[0]["balance_cents"]
        self.assertEqual(cash_bal_after_ref, -1500)

    def test_split_payment_and_reports_and_held_tickets(self) -> None:
        # Hold a cart and recall it
        hid = pos_store.hold_cart(self.con, {
            "label": "Customer A",
            "customer_name": "Customer A",
            "items": [{"name": "Shop Rag Pack", "qty": 2, "unit_price_cents": 500, "taxable": 1}],
        })
        self.assertEqual(len(pos_store.list_held_carts(self.con)), 1)
        recalled = pos_store.pop_held_cart(self.con, hid)
        self.assertEqual(recalled["label"], "Customer A")
        self.assertEqual(len(pos_store.list_held_carts(self.con)), 0)

        # Split payment ($20 cash + $33 card on $53.00 total = $50 + 6% tax)
        bundle = pos_store.complete_sale(
            self.con,
            {
                "items": [{"name": "Welding Rod Box", "category": "Welding", "qty": 1, "unit_price_cents": 5000, "taxable": 1}],
                "payment_method": "split",
                "cash_tendered_cents": 2000,
                "card_cents": 3300,
            },
            settings={"POS_TAX_RATE_PCT": "6.0"},
        )
        self.assertEqual(bundle["sale"]["total_cents"], 5300)
        self.assertEqual(bundle["sale"]["change_due_cents"], 0)

        rep = pos_store.sales_report(self.con)
        self.assertEqual(rep["completed_count"], 1)
        self.assertEqual(rep["cash_cents"], 2000)
        self.assertEqual(rep["card_cents"], 3300)
        self.assertEqual(rep["by_category"][0]["category"], "Welding")

    def test_receipt_text_html_escaping_and_escpos_bytes(self) -> None:
        bundle = pos_store.complete_sale(
            self.con,
            {
                "items": [{"name": "<script>alert(1)</script> Grease", "qty": 1, "unit_price_cents": 1000, "taxable": 0}],
                "customer_name": "<b>Bob</b>",
                "payment_method": "card",
            },
            settings={"POS_TAX_RATE_PCT": "6.0", "OUTREACH_BUSINESS_NAME": "Tomey General Shop"},
        )
        txt = pos_receipt.render_receipt_text(bundle["sale"], bundle["lines"], settings={"OUTREACH_BUSINESS_NAME": "Tomey General Shop"})
        self.assertIn("Tomey General Shop", txt)
        self.assertIn("TOTAL", txt)
        self.assertIn("$10.00", txt)

        html_doc = pos_receipt.render_receipt_html(bundle["sale"], bundle["lines"], nonce="abc123")
        self.assertNotIn("<script>alert(1)</script>", html_doc)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_doc)
        self.assertIn('nonce="abc123"', html_doc)

        raw = pos_receipt.build_escpos_bytes(bundle["sale"], bundle["lines"], open_drawer=True)
        self.assertTrue(raw.startswith(pos_receipt.ESC_INIT))
        self.assertIn(pos_receipt.GS_CUT_PARTIAL, raw)
        self.assertTrue(raw.endswith(pos_receipt.ESC_DRAWER_KICK))


class PosHttpRoutesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = desk.DB
        self._old_pw = desk.PASSWORD
        self._old_cfg = office_settings.HOME_CONFIG
        desk.DB = Path(self._tmp.name) / "desk_pos.db"
        desk.PASSWORD = ""
        office_settings.HOME_CONFIG = Path(self._tmp.name) / "desk.env"
        desk.init()

        self.server = desk.ThreadingHTTPServer(("127.0.0.1", 0), desk.Handler)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        desk.DB = self._old_db
        desk.PASSWORD = self._old_pw
        office_settings.HOME_CONFIG = self._old_cfg
        self._tmp.cleanup()

    def _get(self, path: str) -> tuple[int, str]:
        with urlopen(self.base + path, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")

    def _post_form(self, path: str, fields: dict, *, with_origin: bool = True) -> tuple[int, str]:
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if with_origin:
            headers["Origin"] = self.base
        req = Request(self.base + path, data=urlencode(fields).encode("utf-8"), headers=headers, method="POST")
        with urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")

    def _post_json(self, path: str, payload: dict, *, with_origin: bool = True) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        if with_origin:
            headers["Origin"] = self.base
        req = Request(self.base + path, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_pos_screens_checkout_receipt_csv_and_settings(self) -> None:
        # 1. Sidebar has Point of Sale link and /pos loads cleanly
        code, html_body = self._get("/pos")
        self.assertEqual(code, 200)
        self.assertIn('href="/pos"', html_body)
        self.assertIn("POINT OF SALE", html_body)

        # 2. Same-origin header is enforced on /pos/ POSTs
        with self.assertRaises(HTTPError) as ctx:
            self._post_json("/pos/api/checkout", {"items": []}, with_origin=False)
        self.assertEqual(ctx.exception.code, 403)

        # 3. Open shift + add product + checkout via JSON API
        self._post_form("/pos/shift/open", {"cashier": "Isai", "opening_cash": "150.00"})
        self._post_form("/pos/catalog/save", {
            "sku": "GLOVE-L",
            "barcode": "777888999000",
            "name": "Heavy Work Gloves",
            "category": "Safety",
            "price": "12.00",
            "taxable": "1",
        })
        code, lookup = self._get("/pos/api/lookup?code=777888999000")
        self.assertEqual(code, 200)
        item = json.loads(lookup)["item"]
        self.assertEqual(item["sku"], "GLOVE-L")

        code, res = self._post_json("/pos/api/checkout", {
            "items": [{"catalog_id": item["id"], "qty": 2}],
            "payment_method": "cash",
            "cash_tendered_cents": 3000,
        })
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])
        sale_id = res["sale"]["id"]

        # 4. Receipt page & CSV report render cleanly
        rc, rhtml = self._get(f"/pos/receipt/{sale_id}")
        self.assertEqual(rc, 200)
        self.assertIn("Heavy Work Gloves", rhtml)

        cc, csv_body = self._get("/pos/reports.csv")
        self.assertEqual(cc, 200)
        self.assertIn("receipt_no", csv_body)
        self.assertIn(res["sale"]["receipt_no"], csv_body)

        # 5. All tabs render 200
        for tab in ("catalog", "shifts", "reports"):
            tc, tbody = self._get(f"/pos?tab={tab}")
            self.assertEqual(tc, 200)
            self.assertIn("POINT OF SALE", tbody)

        # 6. POS settings save and render on /settings without exposing forbidden terms
        self._post_form("/settings/save-pos", {
            "POS_REGISTER_NAME": "Front Counter",
            "POS_TAX_RATE_PCT": "6.0",
            "POS_RECEIPT_FOOTER": "Thanks from Tomey General!",
            "POS_PRINTER_MODE": "none",
            "POS_PRINTER_TARGET": "",
            "POS_DRAWER_KICK": "0",
        })
        sc, shtml = self._get("/settings")
        self.assertEqual(sc, 200)
        self.assertIn("Front Counter", shtml)
        self.assertNotIn("credential", shtml.lower())


if __name__ == "__main__":
    unittest.main()
