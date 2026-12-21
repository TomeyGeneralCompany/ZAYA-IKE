"""Tests for El Grande's rewritten local business qualifier and native offline web screens."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from qualifier import qualify


class LocalQualifierTests(unittest.TestCase):
    def test_qualifies_local_business_with_email_phone_and_website(self):
        row = {
            "name": "Harbor Welding LLC",
            "category": "Welding Shop",
            "address": "123 River St, Manistee, MI",
            "phone": "(231) 555-0142",
            "email": "shop@harborwelding.example",
            "email_status": "valid",
            "website": "https://harborwelding.example",
            "website_text": "Custom fabrication, structural steel, and hydraulic repair in Manistee County." * 3,
            "location_verified": 1,
            "open_state": "Open",
        }
        verdict = qualify.qualify(row)
        self.assertEqual(verdict.qualify_status, "qualified")
        self.assertEqual(verdict.service_fit, "email_and_call")
        self.assertGreaterEqual(verdict.quality_score, 80)
        self.assertIn("Welding Shop", verdict.fit_reason)
        self.assertNotIn("AI agent", verdict.fit_reason)
        self.assertNotIn("web_development", verdict.service_fit)

    def test_qualifies_callable_phone_only_prospect_for_power_dialer(self):
        row = {
            "name": "Northshore Marine Repair",
            "category": "Marine Repair",
            "address": "Manistee, MI",
            "phone": "231-555-0188",
            "email": "",
            "website": "https://northshoremarine.example",
            "location_verified": 1,
        }
        verdict = qualify.qualify(row)
        self.assertEqual(verdict.qualify_status, "qualified")
        self.assertEqual(verdict.service_fit, "call_outreach")
        self.assertGreaterEqual(verdict.quality_score, 45)

    def test_preserves_operator_fit_reason_and_replaces_legacy_agency_text(self):
        with patch.dict(os.environ, {"OUTREACH_LOCATION": "Manistee County, MI"}):
            kept = qualify.qualify({
                "name": "Lakeview Fabrication",
                "category": "Fabricator",
                "address": "Manistee, MI",
                "email": "info@lakeviewfab.example",
                "email_status": "valid",
                "fit_reason": "Scrap steel and commercial dumpster pickup candidate",
            })
            self.assertEqual(
                kept.fit_reason,
                "Scrap steel and commercial dumpster pickup candidate",
            )

            replaced = qualify.qualify({
                "name": "Old Lead Shop",
                "category": "Auto Repair",
                "address": "Manistee, MI",
                "email": "service@oldlead.example",
                "email_status": "valid",
                "fit_reason": "established business (80 reviews) — ready for an AI agent to handle inquiry volume",
            })
            self.assertNotIn("AI agent", replaced.fit_reason)
            self.assertIn("Auto Repair", replaced.fit_reason)

    def test_skips_closed_or_unreachable_leads(self):
        closed = qualify.qualify({
            "name": "Closed Diner",
            "open_state": "Permanently closed",
            "email": "hi@closed.example",
            "email_status": "valid",
            "phone": "231-555-0199",
        })
        self.assertEqual(closed.qualify_status, "skip")
        self.assertEqual(closed.quality_score, 0)
        self.assertIsNone(closed.service_fit)

        unreachable = qualify.qualify({
            "name": "Ghost LLC",
            "email": "bad@nowhere.example",
            "email_status": "invalid",
            "phone": "",
        })
        self.assertEqual(unreachable.qualify_status, "skip")
        self.assertEqual(unreachable.quality_score, 0)


class NativeWebScreensTests(unittest.TestCase):
    def test_native_screens_load_offline_without_cdn(self):
        from webui.app import app as flask_app

        client = flask_app.test_client()
        for path in ("/", "/outreach", "/outreach/sender", "/terminal"):
            resp = client.get(path)
            self.assertEqual(resp.status_code, 200, path)
            body = resp.data.decode("utf-8")
            self.assertIn("EL GRANDE", body)
            self.assertIn("/dialer", body)
            self.assertNotIn("cdn.tailwindcss.com", body)


if __name__ == "__main__":
    unittest.main()
