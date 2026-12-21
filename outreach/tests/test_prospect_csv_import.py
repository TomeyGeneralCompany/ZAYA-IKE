"""Tests for generic CSV prospect import (distributable beyond Manistee County)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from storage import store


class ProspectCsvImportTests(unittest.TestCase):
    def test_import_csv_inserts_dedupes_and_marks_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "leads.db"
            with patch.object(store, "DB_PATH", db_path):
                with store.connect() as conn:
                    csv_data = (
                        "business_name,website,email,phone,category,city,notes\n"
                        "Oak Street Bistro,oakstreetbistro.test,info@oakstreetbistro.test,(555) 111-2222,Restaurant,Grand Rapids MI,Busy kitchen\n"
                        "Riverfront Dental,https://riverfrontdental.test,,555-333-4444,Dental Clinic,Grand Rapids MI,\n"
                        ",https://missing-name.test,bad@example.test,,,,\n"
                    )
                    first = store.import_prospects_csv(conn, csv_data, source_label="CSV: grand_rapids.csv")
                    self.assertEqual(first, {"inserted": 2, "updated": 0, "skipped": 1})

                    # Re-importing updates rather than duplicating.
                    second = store.import_prospects_csv(conn, csv_data, source_label="CSV: grand_rapids.csv")
                    self.assertEqual(second, {"inserted": 0, "updated": 2, "skipped": 1})

                    rows = store.initial_contacts(conn)
                    self.assertEqual(len(rows), 2)
                    by_name = {row["name"]: row for row in rows}
                    self.assertEqual(by_name["Oak Street Bistro"]["website"], "https://oakstreetbistro.test")
                    self.assertEqual(by_name["Oak Street Bistro"]["location_verified"], 1)
                    self.assertEqual(by_name["Oak Street Bistro"]["discovery_source"], "CSV: grand_rapids.csv")


if __name__ == "__main__":
    unittest.main()
