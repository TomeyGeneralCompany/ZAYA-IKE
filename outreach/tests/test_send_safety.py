"""Copyright (c) 2026 Tomey General Company, LLC. All rights reserved.

Offline safety suite covering El Grande's email release gates, dry-run
immutability, transient network retries, permanent bounce handling,
suppression enforcement, and HTML escaping.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import smtplib
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import config
from core.logbook import setup_logging
from core.models import Lead
from enrichment import llm_writer
from outreach import _resolve_dry_run, send_one_step
from sequencer import templates
from storage import gate_store, store

setup_logging("test-send-safety")

SAMPLE_WEBSITE_COPY = (
    "Baker Roofing provides residential roof repair and roof replacement. "
    "The company serves homes throughout Manistee County and operates a local crew. "
    "Services include storm repair, roof inspections, shingle replacement, and gutters. "
    "The company works on historic homes and new construction projects. "
    "Business inquiries are handled through its website."
)

SAMPLE_IDENTITY = {
    "phone": "(231) 555-0100",
    "email": "contact@allbydevoll.test",
    "website": "allbydevoll.com",
}

BENEFIT_COPY = {
    "cleanouts": (
        "Your roofing business could use cleanouts to help clear outdated materials "
        "or fixtures from a shop and free room for supplies between seasonal projects."
    ),
    "routine_trash": (
        "Your roofing business could use scheduled business trash pickup to simplify "
        "disposal of packaging and ordinary waste between roof replacement projects."
    ),
    "scrap_metal": (
        "Your roofing business could use scrap metal collection to keep cut metal "
        "flashing and other recyclable offcuts separate from ordinary job-site debris."
    ),
    "construction_debris": (
        "Your roofing business could use construction debris removal to help keep job "
        "sites clear while crews replace shingles and repair roofs."
    ),
    "vehicle_maintenance": (
        "Your roofing business could use vehicle maintenance to help keep work trucks "
        "ready to carry crews and materials between job sites."
    ),
    "snow_removal": (
        "Your roofing business could use snow plowing to help keep a business parking "
        "area and work access clear during winter weather."
    ),
}


def build_valid_draft_json(company_name: str = "Baker Roofing") -> str:
    prospect = {
        "place_key": "k1",
        "name": company_name,
        "category": "Roofer",
        "fit_reason": "Roofing contractor",
        "website": "http://x.com",
    }
    research = llm_writer._make_research(prospect, SAMPLE_WEBSITE_COPY)
    picks = research["service_matches"][:3]
    ids = [entry["service_id"] for entry in picks]
    catalog = llm_writer._service_catalog()
    matched_services = [
        {
            "id": entry["service_id"],
            "service_id": entry["service_id"],
            "description": catalog[entry["service_id"]],
            "reason": entry["reason"],
        }
        for entry in picks
    ]
    section_map = {
        key: llm_writer._template_section(key, prospect, matched_services[0])
        for key in ("greeting", "business_intro", "research_intro", "invitation", "closing")
    }
    section_map["tailored_benefit"] = " ".join(BENEFIT_COPY[sid] for sid in ids)
    body_text = "\n\n".join(section_map[k] for k in llm_writer._ALLOWED_SECTIONS[1:])
    payload = {
        "version": 5,
        "business_research": research,
        "gate_checklist": {
            "evidence_quotes_verified": True,
            "all_three_emails_have_greeting": True,
            "all_three_emails_have_closing_thanks": True,
            "all_three_identify_business_and_services": True,
            "all_three_have_researched_service_benefit": True,
            "all_three_invite_contact": True,
            "all_paragraphs_passed_sequential_gate": True,
        },
        "gates_passed": True,
        "steps": [
            {
                "subject": "a local service question",
                "body": body_text,
                "sections": dict(section_map),
                "service_ids": list(ids),
            }
            for _ in range(3)
        ],
    }
    return json.dumps(payload)


class SendSafetyTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._identity_patch = patch.dict(llm_writer.OUTREACH_IDENTITY, SAMPLE_IDENTITY)
        self._identity_patch.start()
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "safety.db"
        self.now = "2026-07-27T09:00:00"
        self.conn = store.connect(self.db_path)
        sample = Lead(
            place_key="k1",
            name="Baker Roofing",
            category="Roofer",
            address="Manistee, MI",
            phone="2315550199",
            website="http://x.com",
            rating=4.8,
            reviews=62,
            maps_url="https://maps.google.com/?cid=1",
            query="roofers in Manistee, MI",
        )
        store.save_lead(self.conn, sample, self.now, vertical="commercial_contractor")
        store.save_enrichment(
            self.conn,
            "k1",
            "a@x.com",
            ["a@x.com"],
            "homepage",
            "enriched",
            {},
            [],
            "valid",
            self.now,
        )
        store.enqueue_sequence(self.conn, "k1", "commercial_contractor", self.now)

    def tearDown(self) -> None:
        self.conn.close()
        self._tmp.cleanup()
        self._identity_patch.stop()

    def _attach_verified_draft(self) -> None:
        self.conn.execute(
            "UPDATE leads SET website_text = ?, fit_reason = 'Roofing contractor' WHERE place_key = ?",
            (SAMPLE_WEBSITE_COPY, "k1"),
        )
        self.conn.commit()
        store.save_llm_emails(self.conn, "k1", build_valid_draft_json(), self.now)

    def test_live_send_requires_config_and_real_identity(self) -> None:
        with patch.dict(config.SEQUENCE, {"dry_run": True}):
            self.assertEqual(_resolve_dry_run(True), 2)
            self.assertEqual(_resolve_dry_run(False), -1)
        with (
            patch.dict(config.SEQUENCE, {"dry_run": False}),
            patch.object(config, "IDENTITY_IS_PLACEHOLDER", False),
            patch("outreach.IDENTITY_IS_PLACEHOLDER", False),
        ):
            self.assertEqual(_resolve_dry_run(True), -1)
        with (
            patch.dict(config.SEQUENCE, {"dry_run": False}),
            patch("outreach.IDENTITY_IS_PLACEHOLDER", True),
        ):
            self.assertEqual(_resolve_dry_run(True), 2)

    def test_dry_run_preserves_state_and_source_change_revokes_gate(self) -> None:
        self._attach_verified_draft()
        snapshot_before = self.conn.execute(
            "SELECT current_step, status, next_send_at FROM outreach_sequences WHERE place_key = 'k1'"
        ).fetchone()
        due_row = store.due_sequences(self.conn, self.now)[0]
        outcome = send_one_step(self.conn, due_row, dry_run=True, now=self.now)
        snapshot_after = self.conn.execute(
            "SELECT current_step, status, next_send_at FROM outreach_sequences WHERE place_key = 'k1'"
        ).fetchone()
        self.assertEqual(outcome, "dry_run")
        self.assertEqual(snapshot_before, snapshot_after)
        self.assertEqual(len(store.due_sequences(self.conn, self.now)), 1)

        self.conn.execute(
            "UPDATE leads SET qualify_status = 'qualified', location_verified = 1 WHERE place_key = 'k1'"
        )
        self.conn.execute("DELETE FROM outreach_sequences WHERE place_key = 'k1'")
        self.conn.commit()
        ready = store.leads_ready_for_outreach(self.conn)
        self.assertEqual(len(ready), 1)
        self.assertEqual(ready[0]["email_gate_status"], "passed")

        gate_store.save_website_text(
            self.conn,
            "k1",
            SAMPLE_WEBSITE_COPY + " The company now offers appliance repair.",
        )
        self.assertEqual(store.lead_row(self.conn, "k1")["email_gate_status"], "blocked")
        self.assertEqual(len(store.leads_missing_emails_copy(self.conn)), 1)

    def test_missing_draft_skips_without_opening_smtp(self) -> None:
        due_row = store.due_sequences(self.conn, self.now)[0]
        with patch("sequencer.mailer.smtplib.SMTP") as mock_smtp:
            outcome = send_one_step(self.conn, due_row, dry_run=False, now=self.now)
        self.assertEqual(outcome, "skipped")
        self.assertFalse(mock_smtp.called)
        state = self.conn.execute(
            "SELECT status FROM outreach_sequences WHERE place_key = 'k1'"
        ).fetchone()[0]
        self.assertEqual(state, "active")

    def test_transient_dns_error_retries_while_refused_address_stops(self) -> None:
        self._attach_verified_draft()
        due_row = store.due_sequences(self.conn, self.now)[0]
        with (
            patch(
                "sequencer.mailer.smtplib.SMTP",
                side_effect=socket.gaierror(11001, "getaddrinfo failed"),
            ),
            patch("sequencer.mailer._credentials", return_value=("me@x.com", "pw")),
            patch("sequencer.mailer.time.sleep"),
        ):
            outcome = send_one_step(self.conn, due_row, dry_run=False, now=self.now)
        self.assertEqual(outcome, "retry_later")
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM outreach_sequences WHERE place_key = 'k1'"
            ).fetchone()[0],
            "active",
        )
        self.assertEqual(len(store.due_sequences(self.conn, self.now)), 1)

        due_row = store.due_sequences(self.conn, self.now)[0]
        with (
            patch(
                "sequencer.mailer.smtplib.SMTP",
                side_effect=smtplib.SMTPRecipientsRefused({"a@x.com": (550, b"no such user")}),
            ),
            patch("sequencer.mailer._credentials", return_value=("me@x.com", "pw")),
        ):
            outcome = send_one_step(self.conn, due_row, dry_run=False, now=self.now)
        self.assertEqual(outcome, "failed")
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM outreach_sequences WHERE place_key = 'k1'"
            ).fetchone()[0],
            "stopped",
        )

    def test_suppressed_recipient_never_touches_smtp(self) -> None:
        self._attach_verified_draft()
        store.add_suppression(self.conn, "a@x.com", "unsubscribe_reply", self.now)
        due_row = store.due_sequences(self.conn, self.now)[0]
        with patch("sequencer.mailer.smtplib.SMTP") as mock_smtp:
            outcome = send_one_step(self.conn, due_row, dry_run=False, now=self.now)
        self.assertEqual(outcome, "skipped")
        self.assertFalse(mock_smtp.called)

    def test_template_rendering_and_html_escaping(self) -> None:
        lead_ctx = {
            "llm_emails": build_valid_draft_json(),
            "email_gate_status": "passed",
            "website_text": SAMPLE_WEBSITE_COPY,
            "name": "Baker Roofing",
            "category": "Roofer",
            "fit_reason": "Roofing contractor",
            "website": "http://x.com",
        }
        rendered = templates.render_email("dental", 0, lead_ctx)
        self.assertIsNotNone(rendered)
        subject, plain_body, html_body = rendered
        self.assertTrue(subject)
        self.assertTrue(plain_body.startswith("Hello Baker Roofing team,"))
        self.assertNotIn("[BOOK_LINK]", plain_body)
        self.assertIn("(231) 555-0100", plain_body)
        self.assertIn("contact@allbydevoll.test", plain_body)
        self.assertIn("https://allbydevoll.com", plain_body)
        self.assertIn('href="tel:2315550100"', html_body)
        self.assertIn('href="mailto:contact@allbydevoll.test"', html_body)
        self.assertIn('href="https://allbydevoll.com"', html_body)
        self.assertIn("UNSUBSCRIBE", plain_body.upper())
        self.assertNotIn("{", html_body.split("<body", 1)[1])

        injected = json.loads(build_valid_draft_json())
        injected["steps"][0]["sections"]["tailored_benefit"] += " <script>alert(x)</script>"
        injected["steps"][0]["body"] = "\n\n".join(
            injected["steps"][0]["sections"][k] for k in llm_writer._ALLOWED_SECTIONS[1:]
        )
        _, _, escaped_html = templates.render_email(
            "dental", 0, {**lead_ctx, "llm_emails": json.dumps(injected)}
        )
        self.assertNotIn("<script>alert", escaped_html)
        self.assertIn("&lt;script&gt;", escaped_html)
        self.assertIsNone(templates.render_email("dental", 0, {}))


if __name__ == "__main__":
    unittest.main()
