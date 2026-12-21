"""Tests for the Twilio Power Dialer / Live Bridge module, storage, and Flask routes."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import httpx

from dialer import bridge
from storage import store
from webui.app import app as flask_app


SAMPLE_SID = "AC" + ("a1" * 16)
SAMPLE_CALL_SID = "CA" + ("b2" * 16)
SAMPLE_CFG = {
    "provider": "twilio",
    "twilio_account_sid": SAMPLE_SID,
    "twilio_auth_token": "test-auth-token-not-real",
    "from_number": "+12315550100",
    "agent_phone": "+12315550199",
    "mode": "prospect_first",
    "daily_call_cap": 3,
    "whisper": True,
    "call_window_start_hour": 8,
    "call_window_end_hour": 20,
    "dial_timeout_s": 25,
}


def _open_temp_db(tmp_dir: str) -> tuple[Path, sqlite3.Connection]:
    db_path = Path(tmp_dir) / "dialer_test.db"
    conn = store.connect(db_path)
    return db_path, conn


def _seed_lead(conn, place_key="lead:1", name="Harbor Machine & Welding",
               phone="(231) 555-0142", email="shop@harbormachine.example",
               website="https://harbormachine.example", fit_reason="Hydraulic shop"):
    now = "2026-12-02T10:00:00"
    conn.execute(
        """INSERT INTO leads
               (place_key, name, category, address, phone, website, email,
                email_status, fit_reason, discovery_source, first_seen, last_seen,
                business_research_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'valid', ?, 'Manistee Chamber', ?, ?, ?)""",
        (
            place_key, name, "Machine Shop", "Manistee, MI", phone, website,
            email, fit_reason, now, now,
            json.dumps({"facts": [{"claim": "Operates CNC and hydraulic presses"}]}),
        ),
    )
    conn.commit()


class PowerDialerUnitTests(unittest.TestCase):
    def test_phone_normalization_and_safety_blocks(self):
        self.assertEqual(bridge.normalize_e164("(231) 555-0142"), "+12315550142")
        self.assertEqual(bridge.normalize_e164("1-231-555-0142 ext 4"), "+12315550142")
        self.assertEqual(bridge.normalize_e164("+12315550142"), "+12315550142")
        for bad in ("", "911", "1-911", "988", "411", "12345", "abc", "(011) 555-0100"):
            with self.assertRaises(bridge.DialerError):
                bridge.normalize_e164(bad)

    def test_sid_validation_blocks_path_injection(self):
        self.assertEqual(bridge.validate_account_sid(SAMPLE_SID), SAMPLE_SID)
        self.assertEqual(bridge.validate_call_sid(SAMPLE_CALL_SID), SAMPLE_CALL_SID)
        with self.assertRaises(bridge.DialerError):
            bridge.validate_account_sid("../other")
        with self.assertRaises(bridge.DialerError):
            bridge.validate_call_sid("CA123/../../Accounts")

    def test_twiml_generation_for_both_modes_and_xml_escaping(self):
        pf = bridge.build_bridge_twiml(
            mode="prospect_first",
            prospect_phone="(231) 555-0142",
            agent_phone="(231) 555-0199",
            from_number="(231) 555-0100",
            business_name="Bob's <Welding> & Co",
        )
        self.assertIn('<Dial callerId="+12315550100" timeout="25">', pf)
        self.assertIn("<Number>+12315550199</Number>", pf)
        self.assertNotIn("<Say", pf)

        af = bridge.build_bridge_twiml(
            mode="agent_first",
            prospect_phone="(231) 555-0142",
            agent_phone="(231) 555-0199",
            from_number="(231) 555-0100",
            business_name="Bob's <Welding> & Co",
            whisper=True,
        )
        self.assertIn("<Number>+12315550142</Number>", af)
        self.assertIn("Bob&apos;s &lt;Welding&gt; &amp; Co", af)
        self.assertNotIn("<Welding>", af)

    def test_place_bridge_call_logs_enforces_hours_cap_and_dnc(self):
        recorded_requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            recorded_requests.append((request.method, str(request.url), request.content.decode()))
            if request.method == "POST" and request.url.path.endswith("/Calls.json"):
                return httpx.Response(201, json={"sid": SAMPLE_CALL_SID, "status": "queued"})
            if request.method == "GET" and request.url.path.endswith(f"/{SAMPLE_CALL_SID}.json"):
                return httpx.Response(200, json={"sid": SAMPLE_CALL_SID, "status": "completed", "duration": "42"})
            if request.method == "POST" and request.url.path.endswith(f"/{SAMPLE_CALL_SID}.json"):
                return httpx.Response(200, json={"sid": SAMPLE_CALL_SID, "status": "completed"})
            return httpx.Response(404, json={"message": "Not found"})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        daytime = datetime(2026, 12, 2, 11, 30, 0)
        nighttime = datetime(2026, 12, 2, 22, 15, 0)

        with tempfile.TemporaryDirectory() as tmp:
            _, conn = _open_temp_db(tmp)
            try:
                _seed_lead(conn)

                # Blocked outside calling hours unless overridden
                with self.assertRaises(bridge.DialerError) as ctx:
                    bridge.place_bridge_call(
                        conn, place_key="lead:1", cfg=SAMPLE_CFG,
                        http_client=client, now=nighttime,
                    )
                self.assertIn("calling hours", str(ctx.exception).lower())

                # Succeeds during daytime hours in prospect_first mode
                res = bridge.place_bridge_call(
                    conn, place_key="lead:1", cfg=SAMPLE_CFG,
                    http_client=client, now=daytime,
                )
                self.assertTrue(res["ok"])
                self.assertEqual(res["call_sid"], SAMPLE_CALL_SID)
                self.assertEqual(res["to_number"], "+12315550142")
                self.assertEqual(res["mode"], "prospect_first")
                self.assertEqual(len(recorded_requests), 1)
                self.assertIn(f"/Accounts/{SAMPLE_SID}/Calls.json", recorded_requests[0][1])
                self.assertIn("To=%2B12315550142", recorded_requests[0][2])

                # Status polling updates call_log duration & terminal state
                st = bridge.fetch_call_status(
                    SAMPLE_CALL_SID, conn=conn, cfg=SAMPLE_CFG, http_client=client
                )
                self.assertTrue(st["terminal"])
                self.assertEqual(st["duration_s"], 42)

                # Hangup sends Status=completed
                hu = bridge.hangup_call(
                    SAMPLE_CALL_SID, conn=conn, cfg=SAMPLE_CFG, http_client=client
                )
                self.assertEqual(hu["status"], "completed")

                # Daily cap enforced (cap=3 -> place 2 more, 4th blocked)
                bridge.place_bridge_call(
                    conn, place_key="lead:1", mode_override="agent_first",
                    cfg=SAMPLE_CFG, http_client=client, now=daytime,
                )
                bridge.place_bridge_call(
                    conn, place_key="lead:1", cfg=SAMPLE_CFG,
                    http_client=client, now=daytime,
                )
                with self.assertRaises(bridge.DialerError) as cap_ctx:
                    bridge.place_bridge_call(
                        conn, place_key="lead:1", cfg=SAMPLE_CFG,
                        http_client=client, now=daytime,
                    )
                self.assertIn("daily call cap", str(cap_ctx.exception).lower())

                # Marking Do Not Call suppresses phone AND email AND stops sequence
                store.enqueue_sequence(conn, "lead:1", "default", "2026-12-02T10:00:00")
                disp = store.record_call_disposition(
                    conn, place_key="lead:1", disposition="do_not_call",
                    notes="Owner asked not to call again",
                    now="2026-12-02T11:35:00",
                )
                self.assertTrue(disp["suppressed"])
                self.assertTrue(store.is_call_suppressed(conn, "(231) 555-0142"))
                self.assertTrue(store.is_suppressed(conn, "shop@harbormachine.example"))
                seq_status = conn.execute(
                    "SELECT status FROM outreach_sequences WHERE place_key='lead:1'"
                ).fetchone()[0]
                self.assertEqual(seq_status, "stopped")

                # Subsequent call attempt blocked by DNC even with higher cap
                higher_cap = {**SAMPLE_CFG, "daily_call_cap": 50}
                with self.assertRaises(bridge.DialerError) as dnc_ctx:
                    bridge.place_bridge_call(
                        conn, place_key="lead:1", cfg=higher_cap,
                        http_client=client, now=daytime,
                    )
                self.assertIn("do not call", str(dnc_ctx.exception).lower())
            finally:
                conn.close()
                client.close()

    def test_test_call_only_dials_agent_phone(self):
        seen_body = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_body.append(request.content.decode())
            return httpx.Response(201, json={"sid": SAMPLE_CALL_SID, "status": "queued"})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        try:
            res = bridge.place_test_call(cfg=SAMPLE_CFG, http_client=client)
            self.assertTrue(res["ok"])
            self.assertEqual(res["to_number"], "+12315550199")
            self.assertIn("To=%2B12315550199", seen_body[0])
        finally:
            client.close()

    def test_queue_prioritizes_callbacks_and_flask_routes_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, conn = _open_temp_db(tmp)
            try:
                _seed_lead(conn, place_key="lead:new", name="Alpha Foundry", phone="231-555-0111")
                _seed_lead(conn, place_key="lead:cb", name="Zeta Auto", phone="231-555-0122")
                store.record_call_disposition(
                    conn, place_key="lead:cb", disposition="callback",
                    notes="Ask for Dave", callback_at="2026-12-02T09:00:00",
                    now="2026-12-01T15:00:00",
                )
            finally:
                conn.close()

            with patch.object(store, "DB_PATH", db_path),                  patch.object(bridge, "dialer_config", return_value=SAMPLE_CFG):
                client = flask_app.test_client()
                page = client.get("/dialer")
                self.assertEqual(page.status_code, 200)
                self.assertIn(b"Power Dialer", page.data)

                q = client.get("/api/dialer/queue")
                self.assertEqual(q.status_code, 200)
                payload = q.get_json()
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["queue"][0]["place_key"], "lead:cb")
                self.assertTrue(payload["queue"][0]["is_due_callback"])
                self.assertEqual(payload["queue"][1]["place_key"], "lead:new")

                d = client.post("/api/dialer/disposition", json={
                    "place_key": "lead:new",
                    "disposition": "interested",
                    "notes": "Wants hydraulic quote next week",
                })
                self.assertEqual(d.status_code, 200)
                self.assertEqual(d.get_json()["disposition"], "interested")


if __name__ == "__main__":
    unittest.main()
