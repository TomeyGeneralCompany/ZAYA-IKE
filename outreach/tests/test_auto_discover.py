"""Tests for daily/on-empty Chamber + Google discovery, dedupe, and website scanning."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

OUTLEAD_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if OUTLEAD_ROOT not in sys.path:
    sys.path.insert(0, OUTLEAD_ROOT)

import auto_discover
import automatic_sender
from core.models import Lead
from enrichment import llm_writer
from enrichment.harvester import EnrichResult
from storage import store
from tests.test_automatic_sender import _SITE_TEXT, _valid_draft_for


class AutoDiscoverTests(unittest.TestCase):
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
        self.db_patch.start()
        self.home_patch.start()
        self.identity_patch.start()

    def tearDown(self):
        self.identity_patch.stop()
        self.home_patch.stop()
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_cross_source_dedupe_merges_chamber_google_and_csv(self):
        with store.connect() as conn:
            # 1. Found on Chamber of Commerce with website (no email on listing)
            pk1, is_new1 = store.record_directory_lead(
                conn,
                {
                    "name": "Tomey General Company",
                    "website": "https://tomeygeneralcompanyllc.com/",
                    "address": "123 River St, Manistee, MI 49660",
                    "phone": "(231) 555-0199",
                    "category": "Local Services",
                    "source_url": "https://business.manisteechamber.com/list/member/tomey",
                },
                source="Manistee Area Chamber of Commerce",
                now="2026-12-02T08:00:00",
                location_verified=True,
            )
            self.assertTrue(is_new1)

            # 2. Same company found on Google Maps with slightly different name & www. URL
            google_lead = Lead(
                name="Tomey General Co. LLC",
                category="Service establishment",
                address="123 River St, Manistee, MI 49660",
                phone="231-555-0199",
                website="https://www.tomeygeneralcompanyllc.com",
                rating=4.9,
                reviews=27,
                maps_url="https://maps.google.com/?cid=12345",
                place_key="ChIJ_tomey_google_123",
                query="local businesses in Manistee County, Michigan",
            )
            is_new2 = store.save_lead(conn, google_lead, "2026-12-02T08:05:00", vertical="local")
            self.assertFalse(is_new2)

            # 3. Same company imported via CSV -> still merges cleanly into the single row
            csv_res = store.import_prospects_csv(
                conn,
                "name,website,phone\nTomey General,tomeygeneralcompanyllc.com,2315550199\n",
                now="2026-12-02T08:10:00",
            )
            self.assertEqual(csv_res["inserted"], 0)
            self.assertEqual(csv_res["updated"], 1)

            total = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
            self.assertEqual(total, 1)
            merged = store.lead_row(conn, pk1)
            self.assertEqual(merged["rating"], 4.9)
            self.assertEqual(merged["reviews"], 27)
            self.assertEqual(merged["website"].rstrip("/"), "https://tomeygeneralcompanyllc.com")

    def test_discovery_cadence_runs_once_daily_or_when_queue_empties(self):
        with store.connect() as conn:
            # Never ran before -> should run immediately
            due, reason = auto_discover.should_run_discovery(conn, now="2026-12-02T09:00:00")
            self.assertTrue(due)
            self.assertEqual(reason, "initial_discovery")

            # Seed one pending business with a website and log a completed discovery run
            store.record_directory_lead(
                conn,
                {
                    "name": "Harbor Welding",
                    "website": "https://harborwelding.test",
                    "address": "Manistee, MI 49660",
                    "category": "Welding",
                },
                source="Google Listings",
                now="2026-12-02T09:00:00",
                location_verified=True,
            )
            store.record_discovery_run(
                conn,
                source="chamber",
                query="Manistee Area Chamber",
                started_at="2026-12-02T09:00:00",
                ended_at="2026-12-02T09:01:00",
                found_count=1,
                new_count=1,
                with_website_count=1,
            )

            # 15 minutes later with 1 pending lead -> MUST SKIP discovery
            due2, reason2 = auto_discover.should_run_discovery(conn, now="2026-12-02T09:16:00")
            self.assertFalse(due2)
            self.assertIn("list_ready", reason2)

            # 24+ hours later -> daily refresh triggers even with pending leads
            due3, reason3 = auto_discover.should_run_discovery(conn, now="2026-12-03T09:05:00")
            self.assertTrue(due3)
            self.assertEqual(reason3, "daily_refresh")

            # Empty the queue (mark that lead drafted/passed)
            conn.execute("UPDATE leads SET email_gate_status = 'passed'")
            conn.commit()

            # 30 min after last run (within 2h empty cooldown) -> waits
            due4, _ = auto_discover.should_run_discovery(conn, now="2026-12-02T09:30:00")
            self.assertFalse(due4)

            # 2.5 hours after last run with empty queue -> triggers queue_empty refresh!
            due5, reason5 = auto_discover.should_run_discovery(conn, now="2026-12-02T11:30:00")
            self.assertTrue(due5)
            self.assertEqual(reason5, "queue_empty")

    def test_discovered_website_without_listing_email_gets_scanned_for_email_and_drafted(self):
        """Businesses listed with only a website (no Google/Chamber email) have their site scanned."""
        def fake_chamber(conn, *, now=None, profile_limit=None):
            store.record_directory_lead(
                conn,
                {
                    "name": "Tomey General Company",
                    "website": "https://tomeygeneralcompanyllc.com",
                    "address": "Manistee, MI 49660",
                    "phone": "(231) 555-0101",
                    "category": "Welding & Repair",
                },
                source="Manistee Area Chamber of Commerce",
                now=now,
                location_verified=True,
            )
            store.record_discovery_run(
                conn, source="chamber", query="Chamber", started_at=now, ended_at=now,
                found_count=1, new_count=1, with_website_count=1,
            )
            return {"source": "chamber", "outcome": "ok", "found": 1, "new": 1, "merged": 0, "with_website": 1}

        def fake_google(conn, *, now=None, max_queries=None, limit_per_query=None):
            # Returns the SAME business (should dedupe!) + one new Google-only business with no email
            store.record_directory_lead(
                conn,
                {
                    "name": "Tomey General Company",
                    "website": "https://www.tomeygeneralcompanyllc.com/",
                    "address": "Manistee, MI 49660",
                    "category": "Welding & Repair",
                },
                source="Google Listings",
                now=now,
                location_verified=True,
                query_label="welding in Manistee County, Michigan",
                place_key_prefix="google-places",
            )
            store.record_directory_lead(
                conn,
                {
                    "name": "Lakeside Machine Works",
                    "website": "https://lakesidemachine.test",
                    "address": "Manistee, MI 49660",
                    "phone": "(231) 555-0202",
                    "category": "Machine Shop",
                },
                source="Google Listings",
                now=now,
                location_verified=True,
                query_label="welding in Manistee County, Michigan",
                place_key_prefix="google-places",
            )
            store.record_discovery_run(
                conn, source="google_places", query="welding in Manistee County, Michigan",
                started_at=now, ended_at=now, found_count=2, new_count=1, merged_count=1,
                with_website_count=2,
            )
            return [{"source": "google_places", "outcome": "ok", "found": 2, "new": 1, "merged": 1, "with_website": 2}]

        def fake_harvest(place_key, website):
            if "tomeygeneralcompanyllc" in website:
                email = "tomeygeneralcompany@gmail.com"
            else:
                email = "shop@lakesidemachine.test"
            return EnrichResult(
                place_key=place_key,
                email=email,
                all_emails=[email],
                source="contact",
                status="enriched",
                page_text=_SITE_TEXT,
            )

        completed = MagicMock(returncode=0)
        with patch.dict(os.environ, {"OUTREACH_AUTOSEND_ENABLED": "1"}, clear=False), \
             patch.object(auto_discover, "discover_chamber", side_effect=fake_chamber), \
             patch.object(auto_discover, "discover_google_listings", side_effect=fake_google), \
             patch.object(automatic_sender, "controller_health", return_value={"ok": True, "ollama_ok": True}), \
             patch.object(automatic_sender, "harvest_site", side_effect=fake_harvest), \
             patch.object(automatic_sender.verify, "best_verified", side_effect=lambda emails: (emails[0], "valid") if emails else (None, None)), \
             patch.object(automatic_sender.llm_writer, "compose_emails",
                          side_effect=lambda lead, text, diagnostics=None: _valid_draft_for(lead, text)), \
             patch.object(automatic_sender.subprocess, "run", return_value=completed):
            rc = automatic_sender.main()

        self.assertEqual(rc, 0)
        with store.connect() as conn:
            # Deduplicated to exactly 2 businesses, both had their websites scanned for emails & drafted!
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0], 2)
            ready = store.leads_ready_for_outreach(conn)
            self.assertEqual(len(ready), 2)
            self.assertEqual(
                {row["email"] for row in ready},
                {"tomeygeneralcompany@gmail.com", "shop@lakesidemachine.test"},
            )
            runs = store.recent_discovery_runs(conn)
            self.assertEqual(len(runs), 2)


if __name__ == "__main__":
    unittest.main()
