"""Unit tests for v0.30.0 General Company Command Suite (all 6 modules)."""

from __future__ import annotations

from datetime import date, timedelta
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

OUTREACH_DIR = Path(__file__).resolve().parent.parent
INTEGRATIONS_DIR = OUTREACH_DIR.parent / "integrations" / "all_by_devoll"
for p in (str(OUTREACH_DIR), str(INTEGRATIONS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


class CommandSuiteTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_env = dict(os.environ)
        os.environ["OUTLEAD_HOME"] = self._tmp.name
        os.environ["OUTLEAD_ENV_FILE"] = str(Path(self._tmp.name) / "desk.env")
        os.environ["SMTP_EMAIL"] = ""
        os.environ["SMTP_PASSWORD"] = ""
        os.environ["CMD_ALERT_EMAIL"] = "owner@tomeygeneral.test"
        os.environ["CMD_PUSH_URL"] = ""

        import config
        config.OUTLEAD_HOME = Path(self._tmp.name)
        config.DB_PATH = config.OUTLEAD_HOME / "leads.db"
        config.EXPORTS_DIR = config.OUTLEAD_HOME / "exports"

        from acquisitions import store as acq_store
        from command import store as cmd_store
        acq_store.DB_PATH = config.DB_PATH
        cmd_store.DB_PATH = config.DB_PATH

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._orig_env)
        self._tmp.cleanup()

    def test_v30_all_six_command_modules_and_routes(self) -> None:
        from acquisitions import store as acq_store
        from command import ops as cmd_ops, scanners as cmd_scanners, store as cmd_store
        from webui import app as web_app

        conn = cmd_store.connect()
        try:
            # --- 1. Public Bids & Municipal RFP Hunter ---
            fake_bid_hits = [
                {
                    "url": "https://www.manisteemi.gov/bids/snow-grounds-rfp",
                    "title": "City of Manistee RFP — Grounds Maintenance & Snow Removal ($42,000)",
                    "snippet": "Request for Proposal due 2027-03-15 for property maintenance and snow removal in Manistee County.",
                }
            ]
            with patch.object(cmd_scanners.acq_scanner, "_search_web_multi", return_value=fake_bid_hits):
                b_res = cmd_scanners.scan_public_bids(conn, max_queries=1, max_per_query=3)
            self.assertEqual(b_res["new"], 1)
            bids = cmd_store.list_bids(conn)
            self.assertEqual(len(bids), 1)
            self.assertGreaterEqual(bids[0]["fit_score"], 70)
            pdf_b, fname_b, _ = cmd_ops.generate_bid_cover_pdf(bids[0], save_copy=False)
            self.assertTrue(pdf_b.startswith(b"%PDF"))
            self.assertIn("Bid-Cover", fname_b)

            # --- 2. Distressed Property Radar + Push to Acquisitions + Owner Letter PDF ---
            fake_dist_hits = [
                {
                    "url": "https://www.tax-sale.info/manistee/412-maple",
                    "title": "412 Maple St Duplex — Manistee County Tax Foreclosure Auction",
                    "snippet": "Delinquent tax auction min bid $14,500 on residential duplex in Manistee County. Sale 2027-08-05.",
                }
            ]
            with patch.object(cmd_scanners.acq_scanner, "_search_web_multi", return_value=fake_dist_hits):
                d_res = cmd_scanners.scan_distressed_properties(conn, max_queries=1, max_per_query=3)
            self.assertEqual(d_res["new"], 1)
            props = cmd_store.list_distressed(conn)
            self.assertEqual(props[0]["distress_type"], "tax_foreclosure")
            ok_push, deal_id, _ = cmd_scanners.push_distressed_to_acquisitions(conn, props[0]["id"])
            self.assertTrue(ok_push)
            self.assertGreater(deal_id, 0)
            acq_conn = acq_store.connect()
            try:
                pushed_deal = acq_store.get_deal(acq_conn, deal_id)
                self.assertIsNotNone(pushed_deal)
                self.assertEqual(pushed_deal["asset_type"], "real_estate")
            finally:
                acq_conn.close()
            pdf_l, fname_l, _ = cmd_ops.generate_distressed_letter_pdf(props[0], save_copy=False)
            self.assertTrue(pdf_l.startswith(b"%PDF"))
            self.assertIn("Owner-Letter", fname_l)

            # --- 3. Rural & Rehab Grants Hunter (Core MI programs + Grants.gov API) ---
            fake_grants_resp = MagicMock()
            fake_grants_resp.status_code = 200
            fake_grants_resp.json.return_value = {
                "data": {"oppHits": [{
                    "id": "355001", "number": "USDA-RD-2027", "title": "Rural Housing Rehabilitation Grant",
                    "agency": "USDA Rural Development", "closeDate": "2027-06-30", "oppStatus": "posted",
                }]}
            }
            fake_cli = MagicMock()
            fake_cli.post.return_value = fake_grants_resp
            g_res = cmd_scanners.scan_grants(conn, client=fake_cli)
            self.assertGreaterEqual(g_res["new"], 5)  # 4 core MI programs + Grants.gov hit

            # --- 4. Compliance & Rental Ordinance Tracker + 60/30/7-day alerts + auto-roll ---
            s_res = cmd_ops.seed_michigan_manistee_deadlines(conn)
            self.assertGreaterEqual(s_res["added"], 5)
            soon_due = (date.today() + timedelta(days=5)).isoformat()
            cid, _ = cmd_store.upsert_compliance(conn, {
                "item_key": "test-urgent-lara",
                "entity_name": "412 Maple LLC",
                "category": "lara_llc",
                "title": "Urgent Michigan LARA Annual Statement",
                "due_date": soon_due,
                "recurrence": "annual",
                "estimated_cost": 25.0,
            })
            al1 = cmd_ops.check_compliance_alerts(conn)
            self.assertGreaterEqual(al1["alerted"], 1)
            al2 = cmd_ops.check_compliance_alerts(conn)
            self.assertEqual(al2["alerted"], 0)  # deduped inside same window
            rolled = cmd_store.complete_compliance(conn, cid)
            self.assertGreater(rolled["due_date"], soon_due)

            # --- 5. In-House Property & Tenant Operations (West Shore PM -> In-House switch) ---
            pid = cmd_store.add_property(conn, {
                "name": "Manistee River Duplex",
                "address": "412 Maple St, Manistee, MI",
                "county": "Manistee County",
                "management_mode": "west_shore_pm",
                "pm_fee_pct": 10.0,
                "monthly_debt_service": 1100.0,
                "monthly_tax_ins": 350.0,
            })
            cmd_store.add_unit(conn, {
                "property_id": pid,
                "unit_label": "Unit A",
                "beds_baths": "2bd/1ba",
                "monthly_rent": 1400.0,
                "tenant_name": "Alex Tenant",
                "tenant_email": "alex@tenant.test",
            })
            port_pm = cmd_store.rental_portfolio_summary(conn)
            self.assertEqual(port_pm["monthly_pm_fees"], 140.0)
            # While managed by West Shore PM, auto-reminders must NOT target their tenant
            rem_pm = cmd_ops.send_due_rent_reminders(conn)
            self.assertEqual(rem_pm["eligible"], 0)
            # Switch property to In-House -> PM fee drops to $0 & tenant becomes eligible for in-house reminders
            self.assertTrue(cmd_store.toggle_property_management_mode(conn, pid, "in_house"))
            port_ih = cmd_store.rental_portfolio_summary(conn)
            self.assertEqual(port_ih["monthly_pm_fees"], 0.0)
            rem_ih = cmd_ops.send_due_rent_reminders(conn)
            self.assertEqual(rem_ih["eligible"], 1)
            # Maintenance ticket -> Job Desk bridge
            tid = cmd_store.add_maintenance_ticket(conn, {"property_id": pid, "title": "Fix porch light", "estimated_cost": 85.0})
            ok_wo, msg_wo = cmd_ops.push_maintenance_to_job_desk(conn, tid)
            self.assertTrue(ok_wo, msg_wo)
            # Mark rent paid
            lid = port_ih["ledger"][0]["id"]
            self.assertTrue(cmd_store.mark_rent_paid(conn, lid))

            # --- 6. Government & Municipal Surplus Auction Watcher ---
            fake_surp_hits = [
                {
                    "url": "https://www.govdeals.com/asset/12345",
                    "title": "2018 Ford F-250 Utility Pickup Truck — City of Manistee Surplus ($2,400)",
                    "snippet": "Municipal surplus pickup truck in Manistee, Michigan. Current bid $2,400 closes 2027-03-20.",
                }
            ]
            with patch.object(cmd_scanners.acq_scanner, "_search_web_multi", return_value=fake_surp_hits):
                su_res = cmd_scanners.scan_surplus_auctions(conn, max_queries=1, max_per_query=3)
            self.assertEqual(su_res["new"], 1)
            lots = cmd_store.list_surplus(conn)
            self.assertEqual(lots[0]["current_bid"], 2400.0)
        finally:
            conn.close()

        # --- 7. Verify all Command Center Flask routes & PDFs return 200 ---
        client = web_app.app.test_client()
        for path in (
            "/command",
            "/command/bids",
            "/command/distressed",
            "/command/grants",
            "/command/compliance",
            "/command/rentals",
            "/command/surplus",
        ):
            r = client.get(path)
            self.assertEqual(r.status_code, 200, f"Route {path} returned {r.status_code}")

        r_cov = client.get(f"/command/bids/{bids[0]['id']}/cover.pdf")
        self.assertEqual(r_cov.status_code, 200)
        self.assertTrue(r_cov.data.startswith(b"%PDF"))

        r_let = client.get(f"/command/distressed/{props[0]['id']}/letter.pdf")
        self.assertEqual(r_let.status_code, 200)
        self.assertTrue(r_let.data.startswith(b"%PDF"))

        r_save = client.post("/api/command/settings", json={"distressed_counties": "Manistee County, Grand Traverse County"})
        self.assertEqual(r_save.status_code, 200)
        self.assertEqual(os.environ.get("CMD_DISTRESSED_COUNTIES"), "Manistee County, Grand Traverse County")

        # --- 8. Verify automatic_sender._run_command_pass executes cleanly with _run_lock ---
        import automatic_sender
        os.environ["CMD_AUTOPILOT_ENABLED"] = "1"
        with patch.object(cmd_ops, "run_command_tick", return_value={"ok": True}) as mock_tick:
            automatic_sender._run_command_pass()
            self.assertEqual(mock_tick.call_count, 1)


if __name__ == "__main__":
    unittest.main()
