"""End-to-end unit tests for 24/7 Seller-Financing Acquisitions engine & web workspace."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

OUTREACH_DIR = Path(__file__).resolve().parent.parent
DESK_DIR = OUTREACH_DIR.parent / "integrations" / "all_by_devoll"
for p in (str(OUTREACH_DIR), str(DESK_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


class AcquisitionsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._orig_env = dict(os.environ)
        os.environ["OUTLEAD_HOME"] = str(self.tmp / "outreach")
        os.environ["OUTLEAD_ENV_FILE"] = str(self.tmp / "cfg" / "desk.env")
        os.environ["SMTP_EMAIL"] = "buyer@tomeygeneral.example"
        os.environ["SMTP_APP_PASSWORD"] = "app-pass-1234"
        os.environ["OUTREACH_FROM_NAME"] = "Isaiah Tomey"
        os.environ["OUTREACH_BUSINESS_NAME"] = "Tomey General Company LLC"
        os.environ["ACQ_ALERT_EMAIL"] = "owner@tomeygeneral.example"
        (self.tmp / "outreach").mkdir(parents=True, exist_ok=True)
        (self.tmp / "cfg").mkdir(parents=True, exist_ok=True)

        import config
        from storage import store as base_store
        self._orig_cfg_db = config.DB_PATH
        self._orig_store_db = base_store.DB_PATH
        config.DB_PATH = self.tmp / "outreach" / "leads.db"
        base_store.DB_PATH = config.DB_PATH
        import office_settings
        self._orig_home_cfg = office_settings.HOME_CONFIG
        office_settings.HOME_CONFIG = self.tmp / "cfg" / "desk.env"

    def tearDown(self) -> None:
        import config
        from storage import store as base_store
        import office_settings
        office_settings.HOME_CONFIG = self._orig_home_cfg
        config.DB_PATH = self._orig_cfg_db
        base_store.DB_PATH = self._orig_store_db
        os.environ.clear()
        os.environ.update(self._orig_env)
        if hasattr(config, "reload_runtime_settings"):
            config.reload_runtime_settings()
        self._tmp.cleanup()

    def test_seller_financing_scoring(self) -> None:
        from acquisitions import scanner
        score_hi, sigs_hi = scanner.score_seller_financing(
            "Profitable Laundromat — Seller Financing Available! "
            "Owner will carry 20% down on land contract, retiring owner motivated."
        )
        self.assertGreaterEqual(score_hi, 75)
        self.assertTrue(sigs_hi)

        score_cash, _ = scanner.score_seller_financing(
            "Retail Strip Mall — Cash only. No seller financing or terms considered."
        )
        self.assertEqual(score_cash, 0)

    def test_reply_classification_yes_no_info_optout(self) -> None:
        from acquisitions import notifier
        self.assertEqual(
            notifier.classify_reply(
                "Re: Seller-Financing Buyer Inquiry",
                "Yes, the seller is open to seller financing with 15% down. Attached is the NDA.",
            ),
            "interested",
        )
        self.assertEqual(
            notifier.classify_reply(
                "Re: Seller-Financing Buyer Inquiry",
                "Sorry, we're not into that. Cash only.",
            ),
            "declined",
        )
        self.assertEqual(
            notifier.classify_reply(
                "Re: Inquiry",
                "Please send proof of funds and how much down you can put.",
            ),
            "info_requested",
        )
        self.assertEqual(
            notifier.classify_reply(
                "Re: Inquiry",
                "Please remove me and do not contact me again.",
            ),
            "opt_out",
        )

    def test_csv_import_compose_pursue_and_alert(self) -> None:
        from acquisitions import notifier, pursuer, scanner, store as acq_store
        from sequencer.mailer import SendResult

        # Save multi-line custom offer template containing % and quotes
        custom_tpl = (
            'Hi {broker_greeting},\n\nWe can offer 10% down at 6% interest for {deal_title} — '
            '"clean close" guaranteed.\n\nBest,\n{sender_name}'
        )
        pursuer.save_template(custom_tpl)
        self.assertEqual(pursuer.load_template(), custom_tpl)

        conn = acq_store.connect()
        try:
            csv_text = (
                "title,asking_price,broker_email,broker_phone,listing_url,location,asset_type\n"
                "Midwest Self-Storage 42 Units,$450000,broker@example.com,231-555-0199,"
                "https://www.loopnet.com/Listing/self-storage-seller-financing/12345/,Manistee MI,real_estate\n"
            )
            imp = scanner.import_deals_text(conn, csv_text, verify_dns=False)
            self.assertEqual(imp["new"], 1)

            deals = acq_store.list_deals(conn)
            self.assertEqual(len(deals), 1)
            subj, body = pursuer.compose_inquiry(deals[0], step=1)
            self.assertIn("Midwest Self-Storage", subj)
            self.assertIn("10% down at 6% interest", body)
            self.assertIn("https://www.loopnet.com/Listing/self-storage-seller-financing/12345/", body)

            with patch("sequencer.mailer.send_email", return_value=SendResult(status="sent", message_id="<acq-1@tomey>")) as mock_send:
                res = pursuer.pursue_due_deals(conn)
                self.assertEqual(res["sent"], 1)
                self.assertEqual(mock_send.call_count, 1)

            updated = acq_store.get_deal(conn, int(deals[0]["id"]))
            self.assertEqual(updated["stage"], "pursuing")
            self.assertEqual(updated["step_sent"], 1)
            self.assertEqual(updated["last_message_id"], "<acq-1@tomey>")

            # Alert dispatch on YES reply (SMTP + push webhook)
            os.environ["ACQ_PUSH_URL"] = "https://ntfy.sh/test-tomey-acq"
            with patch("sequencer.mailer.send_email", return_value=SendResult(status="sent")) as mock_alert_mail, \
                 patch("httpx.post", return_value=MagicMock(status_code=200)) as mock_push:
                ok = notifier.send_owner_alert(
                    updated,
                    "interested",
                    "Re: Midwest Self-Storage",
                    "Yes, owner will carry 80% for 10 years. Let's sign the NDA!",
                )
                self.assertTrue(ok)
                self.assertEqual(mock_alert_mail.call_count, 1)
                self.assertEqual(mock_push.call_count, 1)
        finally:
            conn.close()

    def test_acquisitions_web_ui_and_apis(self) -> None:
        from webui.app import app

        client = app.test_client()
        resp = client.get("/acquisitions")
        self.assertEqual(resp.status_code, 200)
        html_body = resp.get_data(as_text=True)
        self.assertIn("24/7 Zero-Down Acquisitions", html_body)
        self.assertIn("#000000", html_body)

        # Save settings including multi-line template with % and quotes
        save_r = client.post(
            "/api/acquisitions/settings",
            json={
                "regions": "Michigan, Indiana",
                "asset_focus": "both",
                "max_price": "650000",
                "daily_cap": "12",
                "scan_hours": "4",
                "alert_email": "isaiztomey7@gmail.com",
                "push_url": "https://ntfy.sh/tomey-private",
                "brokerage_urls": "https://www.bizbuysell.com/michigan-businesses-for-sale/\nhttps://www.loopnet.com/",
                "custom_queries": "laundromat seller financing Michigan",
                "offer_template": 'Hi {broker_greeting},\nInterested in 10% down "seller carry" for {deal_title}.',
            },
        )
        self.assertEqual(save_r.status_code, 200, save_r.get_data(as_text=True))
        self.assertTrue(save_r.get_json()["ok"])

        # Import a CSV deal via API and move it to under_contract
        imp_r = client.post(
            "/api/acquisitions/import",
            json={
                "text": "title,asking_price,broker_email,listing_url\nAuto Repair Shop Seller Carry,$290000,deals@broker.test,https://www.bizbuysell.com/Business-Opportunity/auto-shop/99/"
            },
        )
        self.assertEqual(imp_r.status_code, 200)
        self.assertEqual(imp_r.get_json()["new"], 1)

        from acquisitions import store as acq_store
        conn = acq_store.connect()
        try:
            did = int(acq_store.list_deals(conn)[0]["id"])
        finally:
            conn.close()

        st_r = client.post(f"/api/acquisitions/deal/{did}/stage", json={"stage": "under_contract"})
        self.assertEqual(st_r.status_code, 200)
        sum_r = client.get("/api/acquisitions/summary")
        self.assertEqual(sum_r.status_code, 200)
        self.assertEqual(sum_r.get_json()["stats"]["under_contract"], 1)

    def test_automatic_sender_runs_acquisitions_even_when_outreach_paused(self) -> None:
        import automatic_sender

        os.environ["OUTREACH_AUTOSEND_ENABLED"] = "0"
        os.environ["ACQ_AUTOPILOT_ENABLED"] = "1"
        with patch("acquisitions.autopilot.run_tick", return_value={"ok": True, "ran": True}) as mock_tick:
            rc = automatic_sender.main()
            self.assertEqual(rc, 0)
            self.assertEqual(mock_tick.call_count, 1)



    def test_zero_down_priority_queue_strict_filter_and_urgent_alert(self) -> None:
        from acquisitions import notifier, pursuer, scanner, store as acq_store
        from sequencer.mailer import SendResult
        from webui.app import app

        self.assertTrue(scanner.is_zero_down("Profitable Car Wash — 100% seller financing, zero down!"))
        self.assertTrue(scanner.is_zero_down("4-plex rental property subject-to existing mortgage"))
        self.assertFalse(scanner.is_zero_down("Cash only — no seller financing, zero down not accepted"))

        conn = acq_store.connect()
        try:
            csv_text = (
                "title,asking_price,broker_email,listing_url,terms\n"
                "Standard Seller Finance Diner,$350000,standard@broker.test,https://www.bizbuysell.com/diner/1/,Seller financing available 25 percent down\n"
                "Zero Down Storage Facility,$480000,zerodown@broker.test,https://www.loopnet.com/storage/2/,100% seller financing zero down retiring owner\n"
            )
            imp = scanner.import_deals_text(conn, csv_text, verify_dns=False)
            self.assertEqual(imp["new"], 2)

            # With max_sends=1, Zero-Down deal MUST be pursued first ahead of standard seller financing
            sent_targets: list[str] = []
            def _fake_send(to_addr, subject, body, **kwargs):
                sent_targets.append(to_addr)
                return SendResult(status="sent", message_id="<zd-1@tomey>")

            with patch("sequencer.mailer.send_email", side_effect=_fake_send):
                res = pursuer.pursue_due_deals(conn, max_sends=1)
                self.assertEqual(res["sent"], 1)
                self.assertEqual(sent_targets, ["zerodown@broker.test"])

            # Strict ACQ_ZERO_DOWN_ONLY=1 skips the remaining standard deal
            os.environ["ACQ_ZERO_DOWN_ONLY"] = "1"
            with patch("sequencer.mailer.send_email", side_effect=_fake_send):
                res2 = pursuer.pursue_due_deals(conn, max_sends=5)
                self.assertEqual(res2["sent"], 0)

            # Zero-down YES reply dispatches [ZERO-DOWN PRIORITY] email & urgent push
            zd_deal = [d for d in acq_store.list_deals(conn, zero_down_only=True)][0]
            self.assertEqual(zd_deal["zero_down"], 1)
            os.environ["ACQ_PUSH_URL"] = "https://ntfy.sh/test-tomey-zd"
            with patch("sequencer.mailer.send_email", return_value=SendResult(status="sent")) as m_mail, \
                 patch("httpx.post", return_value=MagicMock(status_code=200)) as m_push:
                ok = notifier.send_owner_alert(
                    zd_deal,
                    "interested",
                    "Re: Zero Down Storage Facility",
                    "Yes! Owner is open to zero down 100% seller financing. Let's sign paperwork.",
                )
                self.assertTrue(ok)
                self.assertIn("[ZERO-DOWN PRIORITY]", m_mail.call_args.args[1])
                self.assertEqual(m_push.call_args.kwargs["headers"]["Priority"], "urgent")
        finally:
            conn.close()

        # Verify /acquisitions?filter=zero_down only displays zero-down deal + badge
        client = app.test_client()
        r_zd = client.get("/acquisitions?filter=zero_down")
        self.assertEqual(r_zd.status_code, 200)
        body = r_zd.get_data(as_text=True)
        self.assertIn("Zero Down Storage Facility", body)
        self.assertIn("ZERO-DOWN PRIORITY", body)
        self.assertNotIn("Standard Seller Finance Diner", body)

        # Save strict zero-down toggle via settings API
        r_save = client.post("/api/acquisitions/settings", json={"zero_down_only": "1", "regions": "Michigan"})
        self.assertEqual(r_save.status_code, 200)
        self.assertEqual(os.environ.get("ACQ_ZERO_DOWN_ONLY"), "1")



    def test_v20_underwriting_loi_pdf_subsidiaries_multichannel_and_digest(self) -> None:
        from acquisitions import documents, multichannel, notifier, pursuer, scanner, store as acq_store, underwriter
        from sequencer.mailer import SendResult
        from webui.app import app

        # 1. Underwriting DSCR & overpriced trap filter
        uw_good = underwriter.underwrite_deal({"asking_price": "$400,000", "cash_flow": "$120,000"}, annual_rate_pct=7.0, term_years=10)
        self.assertEqual(uw_good["verdict"], "CASH_FLOW_POSITIVE")
        self.assertGreaterEqual(uw_good["dscr"], 1.25)
        self.assertGreater(uw_good["monthly_net"], 0)

        uw_bad = underwriter.underwrite_deal({"asking_price": "$900,000", "cash_flow": "$55,000"}, annual_rate_pct=7.0, term_years=10)
        self.assertEqual(uw_bad["verdict"], "OVERPRICED")
        self.assertLess(uw_bad["dscr"], 1.0)

        conn = acq_store.connect()
        try:
            csv_text = (
                "title,asking_price,cash_flow,broker_email,broker_phone,listing_url,terms\n"
                "Cash-Flowing Mobile Mechanic Route,$300000,$110000,good@broker.test,231-555-0101,https://www.bizbuysell.com/mech/10/,100% seller financing zero down\n"
                "Overpriced Boutique,$900000,$45000,bad@broker.test,231-555-0102,https://www.bizbuysell.com/boutique/11/,seller financing zero down\n"
            )
            scanner.import_deals_text(conn, csv_text, verify_dns=False)

            # ACQ_SKIP_OVERPRICED=1 must skip the overpriced deal and pursue only the cash-flowing one
            os.environ["ACQ_SKIP_OVERPRICED"] = "1"
            sent_to: list[str] = []
            def _fake_mail(to_addr, subj, body, **kw):
                sent_to.append(to_addr)
                return SendResult(status="sent", message_id="<uw-1@tomey>")

            with patch("sequencer.mailer.send_email", side_effect=_fake_mail):
                res = pursuer.pursue_due_deals(conn, max_sends=5)
                self.assertEqual(res["sent"], 1)
                self.assertEqual(sent_to, ["good@broker.test"])

            # 2. Subsidiaries & Fold-In vs. Standalone Advisor
            acq_store.upsert_subsidiary(conn, {
                "name": "All By DeVoll LLC",
                "industry": "Mobile Mechanic & Hauling",
                "monthly_revenue": "14000",
                "monthly_expenses": "7500",
                "cash_reserve": "20000",
                "manager_name": "Lead Tech",
                "autonomy_score": 8,
            })
            subs = acq_store.list_subsidiaries(conn)
            self.assertEqual(len(subs), 1)
            self.assertEqual(subs[0]["monthly_net"], 6500)

            good_deal = acq_store.list_deals(conn, cash_flow_positive_only=True)[0]
            struct_biz = underwriter.analyze_structure(good_deal, subs)
            self.assertEqual(struct_biz["recommendation"], "FOLD_INTO_SUBSIDIARY")
            self.assertEqual(struct_biz["matched_subsidiary"], "All By DeVoll LLC")

            struct_re = underwriter.analyze_structure({"title": "12-Unit Apartment", "asset_type": "real_estate", "asking_price_num": 650000}, subs)
            self.assertEqual(struct_re["recommendation"], "RUN_STANDALONE")

            # 3. Twilio SMS pursuit
            os.environ["ACQ_SMS_ENABLED"] = "1"
            os.environ["TWILIO_ACCOUNT_SID"] = "AC" + "1" * 32
            os.environ["TWILIO_AUTH_TOKEN"] = "tok123"
            os.environ["TWILIO_FROM_NUMBER"] = "+12315550000"
            mock_resp = MagicMock(status_code=201, headers={"content-type": "application/json"})
            mock_resp.json.return_value = {"sid": "SM12345"}
            with patch("httpx.post", return_value=mock_resp) as m_sms:
                sms_res = multichannel.pursue_sms_deals(conn, max_sms=5)
                self.assertEqual(sms_res["sent"], 1)
                self.assertEqual(m_sms.call_count, 1)

            # 4. Auto-screening buyer-bio reply (sends once, never duplicates)
            os.environ["ACQ_AUTO_SCREEN_REPLY"] = "1"
            with patch("sequencer.mailer.send_email", return_value=SendResult(status="sent", message_id="<bio-1@tomey>")) as m_bio:
                ok1 = notifier.maybe_send_screening_reply(
                    conn, good_deal, "info_requested", "Re: Inquiry", "Can you tell me about your buyer profile and acquisition criteria?"
                )
                self.assertTrue(ok1)
                refreshed = acq_store.get_deal(conn, int(good_deal["id"]))
                ok2 = notifier.maybe_send_screening_reply(
                    conn, refreshed, "info_requested", "Re: Inquiry", "Tell me about your buyer profile"
                )
                self.assertFalse(ok2)
                self.assertEqual(m_bio.call_count, 1)

            # 5. Daily Executive Digest (once per day)
            os.environ["ACQ_DIGEST_ENABLED"] = "1"
            os.environ["ACQ_DIGEST_HOUR"] = "0"
            with patch("sequencer.mailer.send_email", return_value=SendResult(status="sent")) as m_dig:
                d1 = notifier.send_daily_digest_if_due(conn)
                self.assertTrue(d1["sent"])
                d2 = notifier.send_daily_digest_if_due(conn)
                self.assertFalse(d2["sent"])
                self.assertEqual(d2["reason"], "already_sent_today")
                self.assertEqual(m_dig.call_count, 1)

            good_id = int(good_deal["id"])
        finally:
            conn.close()

        # 6. LOI PDF, Buyer Profile PDF, Subsidiaries API & Read-Only Companion Feed
        client = app.test_client()
        r_loi = client.get(f"/acquisitions/deal/{good_id}/loi.pdf")
        self.assertEqual(r_loi.status_code, 200)
        self.assertEqual(r_loi.mimetype, "application/pdf")
        self.assertTrue(r_loi.data.startswith(b"%PDF-"))
        self.assertGreater(len(r_loi.data), 1000)

        r_bp = client.get("/acquisitions/buyer-profile.pdf")
        self.assertEqual(r_bp.status_code, 200)
        self.assertTrue(r_bp.data.startswith(b"%PDF-"))

        r_comp = client.get("/api/acquisitions/companion")
        self.assertEqual(r_comp.status_code, 200)
        comp = r_comp.get_json()
        self.assertTrue(comp["ok"])
        self.assertEqual(comp["subsidiaries"]["monthly_net"], 6500)
        self.assertEqual(comp["stats"]["cash_flow_positive"], 1)


    def test_v21_offmarket_diligence_seller_notes_and_guardrails(self) -> None:
        from datetime import date, timedelta
        from acquisitions import diligence, notifier, offmarket, pursuer, store as acq_store, treasury
        from sequencer.mailer import SendResult
        from storage import store as base_store
        from webui.app import app

        # 1. Off-market local DB mining (no brokers) + owner-to-owner email template
        base_conn = base_store.connect()
        try:
            base_conn.execute(
                """INSERT INTO leads (place_key, name, category, address, phone, website, email, email_status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    "pk-off-1",
                    "Lakeside Coin Laundromat",
                    "Laundromat",
                    "Traverse City, MI",
                    "231-555-0199",
                    "https://lakesidelaundromat.example",
                    "owner@lakesidelaundromat.example",
                    "valid",
                ),
            )
            base_conn.commit()
        finally:
            base_conn.close()

        conn = acq_store.connect()
        try:
            res_local = offmarket.import_from_local_leads_db(conn, limit=10)
            self.assertEqual(res_local["checked"], 1)
            self.assertEqual(res_local["new"], 1)

            off_deals = [d for d in acq_store.list_deals(conn) if d["platform"] == "off-market-direct"]
            self.assertEqual(len(off_deals), 1)
            off_deal = off_deals[0]
            self.assertEqual(int(off_deal["zero_down"]), 1)

            subj, body = pursuer.compose_inquiry(off_deal, step=1)
            self.assertIn("Confidential Owner-to-Owner Inquiry", subj)
            self.assertIn("zero broker commission", body.lower())

            deal_id = int(off_deal["id"])

            # 2. 10-point Diligence Checklist + Financial Red-Flag Auditor
            items = acq_store.ensure_diligence_checklist(conn, deal_id)
            self.assertEqual(len(items), len(diligence.DEFAULT_CHECKLIST))
            self.assertEqual(len(items), 10)

            risky_text = (
                "2023 revenue $300,000; 2024 revenue $220,000. "
                "Pending IRS tax lien and lease expires in 6 months. "
                "Owner works 65 hours per week and equipment needs repair."
            )
            audit = diligence.audit_financial_text(off_deal, risky_text)
            self.assertEqual(audit["verdict"], "RED_FLAG")
            self.assertGreaterEqual(audit["risk_score"], 50)
            self.assertGreaterEqual(len(audit["red_flags"]), 3)
            self.assertTrue(audit["dont_forget"])

            # 3. Subsidiaries + Seller-Note Ledger + Cash Sweep Treasury
            sub_id = acq_store.upsert_subsidiary(conn, {
                "name": "Northwoods Laundromat LLC",
                "industry": "Laundromat",
                "monthly_revenue": "12000",
                "monthly_expenses": "7000",
                "cash_reserve": "2500",
                "manager_name": "Self",
                "autonomy_score": 3,
            })
            today = date.today()
            due_soon = min(28, max(1, (today + timedelta(days=2)).day))
            balloon_soon = (today + timedelta(days=90)).isoformat()
            note_id = acq_store.upsert_seller_note(conn, {
                "subsidiary_id": str(sub_id),
                "deal_title": "Lakeside Laundromat Note",
                "lender_name": "Robert Miller",
                "original_principal": "200000",
                "current_balance": "200000",
                "interest_rate_pct": "6.0",
                "monthly_payment": "2500",
                "due_day": str(due_soon),
                "balloon_date": balloon_soon,
            })

            tsum = treasury.treasury_summary(conn, today=today)
            self.assertEqual(tsum["subsidiary_net_monthly"], 5000)
            self.assertEqual(tsum["monthly_notes_total"], 2500)
            self.assertEqual(tsum["true_free_cash_flow"], 2500)
            self.assertEqual(tsum["active_notes_count"], 1)
            self.assertEqual(len(tsum["upcoming_balloons"]), 1)

            # 4. Management-by-Exception Guardrails + 1x/day alert throttle
            alerts = treasury.evaluate_guardrails(conn, today=today)
            codes = {a["code"] for a in alerts}
            self.assertIn(f"sub_note_reserve:{sub_id}", codes)
            self.assertIn(f"sub_autonomy:{sub_id}", codes)
            self.assertIn(f"note_balloon:{note_id}", codes)

            os.environ["ACQ_GUARDRAILS_ENABLED"] = "1"
            with patch("sequencer.mailer.send_email", return_value=SendResult(status="sent")) as m_gr:
                g1 = notifier.check_guardrails_and_alert(conn)
                self.assertTrue(g1["sent"])
                self.assertGreaterEqual(g1["alerts"], 2)
                g2 = notifier.check_guardrails_and_alert(conn)
                self.assertFalse(g2["sent"])
                self.assertEqual(g2["reason"], "already_alerted_today")
                self.assertEqual(m_gr.call_count, 1)
        finally:
            conn.close()

        # 5. Web UI & API routes (Diligence page, Checklist toggle, Audit API, Notes Pay API, Companion Feed)
        client = app.test_client()

        r_page = client.get(f"/acquisitions/deal/{deal_id}/diligence")
        self.assertEqual(r_page.status_code, 200)
        self.assertIn(b"Due Diligence &amp; Red-Flag Audit", r_page.data)

        r_chk = client.post(
            f"/api/acquisitions/deal/{deal_id}/diligence",
            json={"item_key": "nda_tax_returns", "status": "done", "note": "Verified CPA returns"},
        )
        self.assertEqual(r_chk.status_code, 200)
        chk_items = {it["item_key"]: it for it in r_chk.get_json()["items"]}
        self.assertEqual(chk_items["nda_tax_returns"]["status"], "done")

        r_aud = client.post(
            f"/api/acquisitions/deal/{deal_id}/audit",
            json={"text": "Pending IRS tax lien and lease expires in 6 months. Declining revenue down 20%.", "source_name": "CIM.txt"},
        )
        self.assertEqual(r_aud.status_code, 200)
        self.assertEqual(r_aud.get_json()["audit"]["verdict"], "RED_FLAG")

        r_pay = client.post(f"/api/acquisitions/notes/{note_id}/pay")
        self.assertEqual(r_pay.status_code, 200)
        pay_data = r_pay.get_json()
        self.assertEqual(pay_data["interest_paid"], 1000)
        self.assertEqual(pay_data["principal_paid"], 1500)
        self.assertEqual(pay_data["new_balance"], 198500)

        r_comp = client.get("/api/acquisitions/companion")
        self.assertEqual(r_comp.status_code, 200)
        comp = r_comp.get_json()
        self.assertTrue(comp["ok"])
        self.assertEqual(comp["treasury"]["true_free_cash_flow"], 2500)
        self.assertEqual(comp["treasury"]["total_note_balance"], 198500)
        self.assertTrue(len(comp["guardrails"]) >= 2)

    def test_v21_1_resilience_direct_feeds_and_sanitizers(self) -> None:
        from acquisitions import autopilot, documents, scanner, store as acq_store
        from webui.app import app

        # 1. Labeled Asking Price must beat an earlier incidental dollar figure
        mock_client = MagicMock()
        sample_html = (
            "<html><head><title>Michigan Auto Shop</title>"
            '<script type="application/ld+json">{"telephone":"231-555-0188"}</script></head><body>'
            "<p>Annual software subscription $1,200. Asking Price: $450,000. "
            "Cash Flow: $160,000. Owner financing available, 100% seller financing.</p>"
            '<a href="mailto:broker@michiganauto.test?subject=Listing">Email Broker</a>'
            "<form action='/inquire'><input name='email'></form></body></html>"
        )
        mock_resp = MagicMock(status_code=200, text=sample_html, url="https://us.businessesforsale.com/us/test-auto.aspx", headers={"content-type": "text/html"})
        mock_client.get.return_value = mock_resp
        deal = scanner.inspect_listing_url(mock_client, "https://us.businessesforsale.com/us/test-auto.aspx", verify_dns=False)
        self.assertIsNotNone(deal)
        self.assertEqual(deal["asking_price"], "$450,000")
        self.assertEqual(deal["asking_price_num"], 450000)
        self.assertEqual(deal["cash_flow"], "$160,000")
        self.assertEqual(deal["zero_down"], 1)
        self.assertEqual(deal["broker_email"], "broker@michiganauto.test")
        self.assertEqual(deal["broker_phone"], "(231) 555-0188")

        # 2. Direct BusinessesForSale + Craigslist parsers extract real links cleanly
        bfs_resp = MagicMock(
            status_code=200,
            text='<a href="https://us.businessesforsale.com/us/great-wash-mi.aspx">Great Car Wash In Michigan</a>',
        )
        mock_client.get.return_value = bfs_resp
        bfs_hits = scanner._scan_businessesforsale_direct(mock_client, ["Michigan"], max_listings=5)
        self.assertEqual(len(bfs_hits), 1)
        self.assertIn("great-wash-mi.aspx", bfs_hits[0]["url"])

        cl_resp = MagicMock(
            status_code=200,
            text='<li class="cl-static-search-result" title="4 Bed Colonial Land Contract"><a href="https://www.craigslist.org/view/d/detroit-test/abc123">link</a></li>',
        )
        mock_client.get.return_value = cl_resp
        cl_hits = scanner._scan_craigslist_direct(mock_client, ["Michigan"], focus="real_estate", max_listings=5)
        self.assertEqual(len(cl_hits), 1)
        self.assertIn("Land Contract", cl_hits[0]["title"])

        # 3. Autopilot isolates a failing phase so downstream phases still execute
        os.environ["ACQ_AUTOPILOT_ENABLED"] = "1"
        conn = acq_store.connect()
        try:
            with patch("acquisitions.notifier.check_replies_and_alert", side_effect=RuntimeError("IMAP down")), \
                 patch("acquisitions.notifier.send_daily_digest_if_due", return_value={"sent": False}), \
                 patch("acquisitions.notifier.check_guardrails_and_alert", return_value={"alerts": 0, "sent": False}), \
                 patch("acquisitions.autopilot._scan_needed", return_value=False), \
                 patch("acquisitions.pursuer.pursue_due_deals", return_value={"sent": 2, "skipped": 0, "errors": 0}) as m_pursue, \
                 patch("acquisitions.multichannel.pursue_sms_deals", return_value={"sent": 0, "skipped": True, "errors": []}), \
                 patch("acquisitions.multichannel.pursue_contact_forms", return_value={"submitted": 0, "skipped": True, "errors": []}):
                tick = autopilot.run_tick(conn)
                self.assertTrue(tick["ok"])
                self.assertIn("error", tick["replies"])
                self.assertEqual(tick["pursue"]["sent"], 2)
                self.assertEqual(m_pursue.call_count, 1)
        finally:
            conn.close()

        # 4. Emoji-filled Craigslist titles sanitize cleanly in PDF LOI generation
        pdf_bytes, _, _ = documents.generate_loi_pdf({
            "id": 99,
            "title": "\U0001f3e1 OPEN HOUSE — Land Contract Deal \U0001f525",
            "asking_price": "$250,000",
            "cash_flow": "$95,000",
            "location": "Detroit, MI",
        })
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertGreater(len(pdf_bytes), 900)

        # 5. Malformed numbers in settings API must not crash with HTTP 500
        client = app.test_client()
        r = client.post("/api/acquisitions/settings", json={
            "regions": "Michigan",
            "daily_cap": "abc",
            "scan_hours": "bad",
            "note_years": "ten",
            "digest_hour": "",
            "note_rate": "oops",
        })
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])

    def test_v26_chamber_aging_owner_harvester_and_3touch_followup(self) -> None:
        from acquisitions import chambers, pursuer, store as acq_store
        from sequencer.mailer import SendResult
        from webui.app import app

        # 1. Aging / retiring-owner signal detector
        sig_old = chambers.detect_aging_owner_signals(
            "Welcome to Manistee Harbor Marine — Family-owned since 1984. Over 40 years serving northern Michigan. Owner retiring soon.",
            current_year=2026,
        )
        self.assertTrue(sig_old["is_aging_owner"])
        self.assertEqual(sig_old["founded_year"], 1984)
        self.assertGreaterEqual(sig_old["years_in_business"], 40)
        self.assertGreaterEqual(sig_old["score_boost"], 12)
        self.assertTrue(any("EST. 1984" in s for s in sig_old["signals"]))

        # 2. Chamber directory HTML extraction + website enrichment + API route
        chamber_html = """
        <div class="gz-list-card">
          <h3 class="gz-card-title">Manistee Harbor Marine</h3>
          <a href="https://manisteeharbormarine.example">Website</a>
          <a href="mailto:owner@manisteeharbormarine.example">Email</a>
          <p>Family-owned boat repair serving Manistee since 1984.</p>
        </div>
        <div class="gz-list-card">
          <h3 class="gz-card-title">Join the Chamber</h3>
          <a href="https://www.manisteechamber.com/join">Join</a>
        </div>
        """
        members = chambers.extract_chamber_members(
            chamber_html, "https://www.manisteechamber.com/list/", default_region="Manistee, MI"
        )
        self.assertEqual(len(members), 1)
        self.assertEqual(members[0]["name"], "Manistee Harbor Marine")
        self.assertEqual(members[0]["email"], "owner@manisteeharbormarine.example")

        mock_ch_resp = MagicMock(status_code=200, text=chamber_html)
        mock_site_resp = MagicMock(
            status_code=200,
            text="<html><title>Manistee Harbor Marine</title><body>Family-owned since 1984. Contact owner@manisteeharbormarine.example or 231-555-0199.</body></html>",
        )
        def _fake_get(url, **kwargs):
            if "manisteeharbormarine.example" in str(url):
                return mock_site_resp
            return mock_ch_resp

        conn = acq_store.connect()
        try:
            with patch("httpx.Client.get", side_effect=_fake_get),                  patch.object(chambers, "DEFAULT_CHAMBERS", (("Manistee Area Chamber", "Manistee, MI", "https://www.manisteechamber.com/list/"),)):
                res = chambers.scan_chambers(conn, max_per_chamber=5)
            self.assertTrue(res["ok"])
            self.assertEqual(res["new"], 1)
            self.assertEqual(res["aging_owners"], 1)

            deals = acq_store.list_deals(conn, limit=10)
            ch_deal = next((d for d in deals if "Manistee Harbor Marine" in d["title"]), None)
            self.assertIsNotNone(ch_deal)
            self.assertEqual(ch_deal["platform"], "off-market-direct")
            self.assertGreaterEqual(int(ch_deal["financing_score"]), 92)
            self.assertIn("EST. 1984", ch_deal["financing_signals"])

            # 3. Governed 3-Touch Follow-Up Cadence (Day 4 & Day 10) + distinct templates + hard-stop on reply
            os.environ["ACQ_FOLLOWUP_ENABLED"] = "1"
            os.environ["ACQ_FOLLOWUP_DAY2"] = "4"
            os.environ["ACQ_FOLLOWUP_DAY3"] = "10"

            subj1, body1 = pursuer.compose_inquiry(ch_deal, step=1)
            subj2, body2 = pursuer.compose_inquiry(ch_deal, step=2)
            subj3, body3 = pursuer.compose_inquiry(ch_deal, step=3)
            self.assertNotEqual(body1, body2)
            self.assertNotEqual(body2, body3)
            self.assertIn("Final brief note", body3)

            sent_log = []
            def _fake_send(to_addr, subject, body, dry_run=False, in_reply_to=None):
                sent_log.append((to_addr, subject, body))
                return SendResult(status="sent", message_id=f"<msg-{len(sent_log)}@tomey.local>")

            with patch("sequencer.mailer.send_email", side_effect=_fake_send):
                r1 = pursuer.pursue_due_deals(conn)
                self.assertEqual(r1["sent"], 1)
                # Force next_send_at into past to simulate Day 4 arriving -> Touch #2 fires
                conn.execute("UPDATE acquisition_deals SET next_send_at = '2020-01-01T00:00:00' WHERE id = ?", (ch_deal["id"],))
                conn.commit()
                r2 = pursuer.pursue_due_deals(conn)
                self.assertEqual(r2["sent"], 1)
                self.assertIn("Re: Confidential Owner-to-Owner Inquiry", sent_log[-1][1])

                # Simulate seller reply -> hard-stop! Touch #3 MUST NOT fire even if next_send_at is past due
                conn.execute(
                    "UPDATE acquisition_deals SET stage = 'replied_interested', next_send_at = '2020-01-01T00:00:00' WHERE id = ?",
                    (ch_deal["id"],),
                )
                conn.commit()
                r3 = pursuer.pursue_due_deals(conn)
                self.assertEqual(r3["sent"], 0)
        finally:
            conn.close()

        # 4. Verify UI & Chamber scan endpoint
        client = app.test_client()
        with patch("httpx.Client.get", side_effect=_fake_get),              patch.object(chambers, "DEFAULT_CHAMBERS", (("Manistee Area Chamber", "Manistee, MI", "https://www.manisteechamber.com/list/"),)):
            r_ch = client.post("/api/acquisitions/chambers/scan", json={})
        self.assertEqual(r_ch.status_code, 200)
        self.assertTrue(r_ch.get_json()["ok"])

        r_page = client.get("/acquisitions")
        self.assertEqual(r_page.status_code, 200)
        self.assertIn(b"Scan Local Chambers (Retiring Owners)", r_page.data)
        self.assertIn(b"Governed 3-Touch Follow-Up Cadence", r_page.data)



    def test_v28_manistee_real_estate_seller_financing_and_west_shore_pm(self):
        """v0.28.0: Manistee County Land Contract scanner, West Shore PM dual pro-forma, PM Brief PDF & 1-click preset."""
        from acquisitions import (
            documents as acq_docs,
            pursuer as acq_pursuer,
            scanner as acq_scanner,
            store as acq_store,
            underwriter as acq_uw,
        )
        from webui import app as web_app

        os.environ["ACQ_REGIONS"] = "Manistee County, Onekama, Bear Lake, Michigan"
        os.environ["ACQ_ASSET_FOCUS"] = "real_estate"
        os.environ["ACQ_PM_PARTNER"] = "West Shore Property Management"
        os.environ["ACQ_PM_FEE_PCT"] = "10.0"
        os.environ["ACQ_RE_OPEX_PCT"] = "30.0"

        # 1. Manistee scanner queries & slug resolution
        self.assertTrue(acq_scanner._is_manistee_region(["Manistee County", "Michigan"]))
        self.assertIn("michigan", acq_scanner._extract_state_slugs(["Manistee County"]))
        qs = acq_scanner.build_scan_queries()
        self.assertTrue(any("Manistee" in q and "land contract" in q.lower() for q in qs))
        self.assertTrue(all("bizbuysell" not in q.lower() for q in qs))

        # 2. Dual West Shore PM vs Self-Managed underwriting
        deal = {
            "id": 901,
            "title": "Manistee River Duplex — Land Contract Available",
            "asset_type": "real_estate",
            "location": "Manistee, MI",
            "asking_price": "$180,000",
            "asking_price_num": 180_000,
            "cash_flow": "$2,800/mo gross rent",
            "cash_flow_num": 33_600,
            "terms_note": "Zero down Michigan Land Contract available",
            "broker_email": "owner@manisteerentals.test",
            "broker_name": "Jim",
        }
        uw = acq_uw.underwrite_deal(deal, annual_rate_pct=7.0, term_years=15, down_pct=0.0)
        self.assertIn("rental_proforma", uw)
        rp = uw["rental_proforma"]
        self.assertEqual(rp["pm_partner"], "West Shore Property Management")
        self.assertEqual(rp["basis"], "gross_rent")
        self.assertEqual(rp["monthly_pm_fee"], 280)
        self.assertGreater(rp["self_managed_monthly_net"], rp["managed_monthly_net"])
        self.assertEqual(rp["annual_pm_savings_inhouse"], 3360)

        # 3. Structure advisor recommends Standalone Property LLC + West Shore PM
        st = acq_uw.analyze_structure(deal, [])
        self.assertEqual(st["recommendation"], "RUN_STANDALONE")
        self.assertIn("West Shore Property Management", st["headline"])

        # 4. Michigan Land Contract outreach email copy
        subj, body = acq_pursuer.compose_inquiry(deal, step=1)
        self.assertIn("Land Contract", subj)
        self.assertIn("Michigan Land Contract", body)
        self.assertIn("local property management", body.lower())

        # 5. Michigan Land Contract LOI PDF + West Shore PM Lease-Up Brief PDF
        loi_bytes, loi_name, _ = acq_docs.generate_loi_pdf(deal, term_years=15, save_copy=False)
        self.assertTrue(loi_bytes.startswith(b"%PDF"))
        self.assertTrue(loi_name.endswith(".pdf"))
        pm_bytes, pm_name, _ = acq_docs.generate_pm_handoff_pdf(deal, save_copy=False)
        self.assertTrue(pm_bytes.startswith(b"%PDF"))
        self.assertIn("PM-Brief", pm_name)

        # 6. Flask preset endpoint + PM Brief PDF route
        conn = acq_store.connect()
        try:
            did, _ = acq_store.upsert_deal(conn, {
                "deal_key": "manistee-re-test-901",
                **{k: v for k, v in deal.items() if k != "id"},
            })
        finally:
            conn.close()
        client = web_app.app.test_client()
        r_pre = client.post("/api/acquisitions/preset/manistee-real-estate")
        self.assertEqual(r_pre.status_code, 200)
        pdata = r_pre.get_json()
        self.assertTrue(pdata["ok"])
        self.assertEqual(pdata["preset"]["ACQ_PM_PARTNER"], "West Shore Property Management")
        self.assertEqual(pdata["preset"]["ACQ_ASSET_FOCUS"], "real_estate")

        r_pdf = client.get(f"/acquisitions/deal/{did}/pm-brief.pdf")
        self.assertEqual(r_pdf.status_code, 200)
        self.assertEqual(r_pdf.mimetype, "application/pdf")
        self.assertTrue(r_pdf.data.startswith(b"%PDF"))

        r_page = client.get("/acquisitions")
        self.assertEqual(r_page.status_code, 200)
        self.assertIn(b"Apply Manistee County Real Estate + West Shore PM Preset", r_page.data)
        self.assertIn(b"West Shore Property Management", r_page.data)


if __name__ == "__main__":
    unittest.main()
