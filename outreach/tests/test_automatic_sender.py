"""Tests for the autonomous research -> qualify -> draft -> send autopilot."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

OUTLEAD_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if OUTLEAD_ROOT not in sys.path:
    sys.path.insert(0, OUTLEAD_ROOT)

import automatic_sender
import config
from enrichment import llm_writer
from enrichment.harvester import EnrichResult
from storage import store

_SITE_TEXT = (
    "Oak Street Welding & Fabrication provides custom steel welding, heavy "
    "equipment fabrication, and shop truck repair across Manistee County. "
    "We operate a fleet of service vehicles and clear scrap metal weekly."
)


def _valid_draft_for(lead: dict, site_text: str) -> str:
    research = llm_writer._make_research(lead, site_text)
    assert research is not None
    catalog = llm_writer._service_catalog()
    matches = research["service_matches"]
    steps = []
    for idx in range(3):
        selected = [matches[(idx + offset) % len(matches)]
                    for offset in range(min(1, len(matches)))]
        service_ids = [item["service_id"] for item in selected]
        services = [
            {
                "id": item["service_id"],
                "service_id": item["service_id"],
                "description": catalog[item["service_id"]],
                "reason": item["reason"],
            }
            for item in selected
        ]
        sections = {}
        for sec in llm_writer._ALLOWED_SECTIONS:
            if sec == "tailored_benefit":
                desc = services[0]["description"]
                sections[sec] = (
                    f"Because {lead['name']} handles steel welding, fabrication, and "
                    f"service vehicles, reliable {desc} can keep shop bays clear "
                    f"and reduce downtime for your crew."
                )
            else:
                sections[sec] = llm_writer._template_section(sec, lead, services[0])
        steps.append({
            "subject": f"local service option {idx + 1}",
            "body": "\n\n".join(sections[s] for s in llm_writer._ALLOWED_SECTIONS[1:]),
            "sections": sections,
            "service_ids": service_ids,
        })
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
        "greeting_name": None,
        "steps": steps,
    }
    return json.dumps(payload, ensure_ascii=False)


class AutomaticSenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "leads.db"
        self.db_patch = patch.object(store, "DB_PATH", self.db_path)
        self.home_patch = patch.object(automatic_sender, "OUTLEAD_HOME", Path(self.tmp.name))
        self.identity_patch = patch.dict(
            llm_writer.OUTREACH_IDENTITY,
            {
                "from_name": "Isaiz Tomey",
                "title": "Owner",
                "business_name": "Tomey General Company",
                "tagline": "mobile mechanic service",
                "location": "Manistee County, Michigan",
                "phone": "(555) 234-5678",
                "email": "hello@tomeygeneral.test",
                "website": "tomeygeneral.test",
            },
            clear=False,
        )
        self.disc_patch = patch.object(
            automatic_sender.auto_discover, "run_discovery_if_needed",
            return_value={"ran": False, "reason": "test_stub", "new": 0, "merged": 0, "with_website": 0, "runs": []},
        )
        self.db_patch.start()
        self.home_patch.start()
        self.identity_patch.start()
        self.disc_patch.start()

    def tearDown(self):
        self.disc_patch.stop()
        self.identity_patch.stop()
        self.home_patch.stop()
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_paused_autosend_does_nothing(self):
        with patch.dict(os.environ, {"OUTREACH_AUTOSEND_ENABLED": "0"}, clear=False), \
             patch.object(automatic_sender, "prepare_pending_leads") as prep, \
             patch.object(automatic_sender.subprocess, "run") as run_sub:
            rc = automatic_sender.main()
        self.assertEqual(rc, 0)
        prep.assert_not_called()
        run_sub.assert_not_called()

    def test_full_autopilot_prepares_csv_and_website_only_leads_then_sends(self):
        csv_data = (
            "business_name,website,email,phone,category,city\n"
            "Oak Welding,https://oakwelding.test,shop@oakwelding.test,(555) 111-2222,Welding,Manistee MI\n"
            "Harbor Fabrication,https://harborfab.test,,(555) 333-4444,Welding,Manistee MI\n"
        )
        with store.connect() as conn:
            store.import_prospects_csv(conn, csv_data)

        def fake_harvest(place_key, website):
            if "harborfab" in website:
                return EnrichResult(
                    place_key=place_key,
                    email="info@harborfab.test",
                    all_emails=["info@harborfab.test"],
                    source="homepage",
                    status="enriched",
                    page_text=_SITE_TEXT,
                )
            return EnrichResult(
                place_key=place_key,
                email="shop@oakwelding.test",
                all_emails=["shop@oakwelding.test"],
                source="homepage",
                status="enriched",
                page_text=_SITE_TEXT,
            )

        def fake_compose(lead, site_text, diagnostics=None):
            return _valid_draft_for(lead, site_text)

        completed = MagicMock(returncode=0)
        with patch.dict(os.environ, {"OUTREACH_AUTOSEND_ENABLED": "1"}, clear=False), \
             patch.object(automatic_sender, "controller_health", return_value={"ok": True, "ollama_ok": True}), \
             patch.object(automatic_sender, "harvest_site", side_effect=fake_harvest), \
             patch.object(automatic_sender.verify, "verify_email", return_value="valid"), \
             patch.object(automatic_sender.verify, "best_verified", side_effect=lambda emails: (emails[0], "valid") if emails else (None, None)), \
             patch.object(automatic_sender.llm_writer, "compose_emails", side_effect=fake_compose), \
             patch.object(automatic_sender.subprocess, "run", return_value=completed) as run_sub:
            rc = automatic_sender.main()

        self.assertEqual(rc, 0)
        run_sub.assert_called_once()
        cmd = run_sub.call_args.args[0]
        self.assertEqual(cmd[-2:], ["outreach.py", "--live"])

        with store.connect() as conn:
            ready = store.leads_ready_for_outreach(conn)
            self.assertEqual(len(ready), 2)
            emails = {row["email"] for row in ready}
            self.assertEqual(emails, {"shop@oakwelding.test", "info@harborfab.test"})
            self.assertTrue(all(row["email_gate_status"] == "passed" for row in ready))

    def test_controller_offline_skips_drafting_without_blocking_send(self):
        csv_data = (
            "business_name,website,email,category\n"
            "Oak Welding,https://oakwelding.test,shop@oakwelding.test,Welding\n"
        )
        with store.connect() as conn:
            store.import_prospects_csv(conn, csv_data)

        completed = MagicMock(returncode=0)
        with patch.dict(os.environ, {"OUTREACH_AUTOSEND_ENABLED": "1"}, clear=False), \
             patch.object(automatic_sender, "controller_health",
                          side_effect=automatic_sender.ControllerUnavailable("offline")), \
             patch.object(automatic_sender.subprocess, "run", return_value=completed) as run_sub:
            rc = automatic_sender.main()

        self.assertEqual(rc, 0)
        run_sub.assert_called_once()
        with store.connect() as conn:
            row = store.initial_contacts(conn)[0]
            full = store.lead_row(conn, row["place_key"])
            self.assertNotEqual(full.get("email_gate_status"), "draft_failed")

    def test_draft_failure_sets_cooldown_so_fresh_leads_go_next(self):
        csv_data = (
            "business_name,website,email,category\n"
            "Alpha Shop,https://alpha.test,a@alpha.test,Welding\n"
            "Beta Shop,https://beta.test,b@beta.test,Welding\n"
        )
        with store.connect() as conn:
            store.import_prospects_csv(conn, csv_data)
            with patch.object(automatic_sender, "controller_health", return_value={"ok": True, "ollama_ok": True}), \
                 patch.object(automatic_sender, "harvest_site",
                              side_effect=lambda pk, w: EnrichResult(pk, None, page_text=_SITE_TEXT, status="enriched")), \
                 patch.object(automatic_sender.verify, "verify_email", return_value="valid"), \
                 patch.object(automatic_sender.llm_writer, "compose_emails", return_value=None):
                res1 = automatic_sender.prepare_pending_leads(
                    conn, batch_limit=1, now="2026-12-02T10:00:00"
                )
            self.assertEqual(res1["draft_failed"], 1)

            # 15 minutes later: the failed lead is in cooldown, so the fresh lead runs instead.
            with patch.object(automatic_sender, "controller_health", return_value={"ok": True, "ollama_ok": True}), \
                 patch.object(automatic_sender, "harvest_site",
                              side_effect=lambda pk, w: EnrichResult(pk, None, page_text=_SITE_TEXT, status="enriched")), \
                 patch.object(automatic_sender.verify, "verify_email", return_value="valid"), \
                 patch.object(automatic_sender.llm_writer, "compose_emails",
                              side_effect=lambda lead, text, diagnostics=None: _valid_draft_for(lead, text)):
                res2 = automatic_sender.prepare_pending_leads(
                    conn, batch_limit=5, now="2026-12-02T10:15:00"
                )
            self.assertEqual(res2["processed"], 1)
            self.assertEqual(res2["drafted"], 1)

    def test_missing_sender_contact_details_stops_without_marking_lead_failed(self):
        csv_data = (
            "business_name,website,email,category\n"
            "Oak Welding,https://oakwelding.test,shop@oakwelding.test,Welding\n"
        )
        with store.connect() as conn:
            store.import_prospects_csv(conn, csv_data)

            def fake_missing_contact(lead, site_text, diagnostics=None):
                if diagnostics is not None:
                    diagnostics.update({"section": "contact details", "reason": "missing business email"})
                return None

            with patch.object(automatic_sender, "controller_health", return_value={"ok": True, "ollama_ok": True}), \
                 patch.object(automatic_sender, "harvest_site",
                              side_effect=lambda pk, w: EnrichResult(pk, None, page_text=_SITE_TEXT, status="enriched")), \
                 patch.object(automatic_sender.verify, "verify_email", return_value="valid"), \
                 patch.object(automatic_sender.llm_writer, "compose_emails", side_effect=fake_missing_contact):
                res = automatic_sender.prepare_pending_leads(conn, batch_limit=5)
            self.assertEqual(res["stopped_reason"], "contact_details")
            row = store.initial_contacts(conn)[0]
            full = store.lead_row(conn, row["place_key"])
            self.assertNotEqual(full.get("email_gate_status"), "draft_failed")

    def test_env_int_bounds_cap_and_batch(self):
        with patch.dict(os.environ, {"OUTREACH_DAILY_SEND_CAP": "35", "OUTREACH_AUTODRAFT_BATCH": "8"}):
            self.assertEqual(config._env_int("OUTREACH_DAILY_SEND_CAP", 20, minimum=1, maximum=500), 35)
            self.assertEqual(config._env_int("OUTREACH_AUTODRAFT_BATCH", 5, minimum=1, maximum=50), 8)
        with patch.dict(os.environ, {"OUTREACH_DAILY_SEND_CAP": "9999", "OUTREACH_AUTODRAFT_BATCH": "bad"}):
            self.assertEqual(config._env_int("OUTREACH_DAILY_SEND_CAP", 20, minimum=1, maximum=500), 500)
            self.assertEqual(config._env_int("OUTREACH_AUTODRAFT_BATCH", 3, minimum=1, maximum=50), 3)


if __name__ == "__main__":
    unittest.main()
