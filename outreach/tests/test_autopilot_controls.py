"""Tests for Autopilot Start/Stop and Business Website controls on Prospects & Outreach."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

OUTREACH_ROOT = Path(__file__).resolve().parent.parent
if str(OUTREACH_ROOT) not in sys.path:
    sys.path.insert(0, str(OUTREACH_ROOT))

from enrichment import llm_writer
from webui import app as webui_app


class AutopilotControlTests(unittest.TestCase):
    def setUp(self):
        self.client = webui_app.app.test_client()
        self._saved_env = {
            "OUTREACH_AUTOSEND_ENABLED": os.environ.get("OUTREACH_AUTOSEND_ENABLED"),
            "OUTREACH_DISCOVERY_ENABLED": os.environ.get("OUTREACH_DISCOVERY_ENABLED"),
            "OUTREACH_WEBSITE": os.environ.get("OUTREACH_WEBSITE"),
        }
        self._saved_site = webui_app.OUTREACH_IDENTITY.get("website")

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        webui_app.OUTREACH_IDENTITY["website"] = self._saved_site
        llm_writer.OUTREACH_IDENTITY["website"] = self._saved_site
        with webui_app._run["lock"]:
            webui_app._run["proc"] = None
            webui_app._run["done"] = True
            webui_app._run["kind"] = None
            webui_app._run["label"] = None

    def test_update_website_validates_and_updates_runtime_identity(self):
        saved_updates = {}

        def fake_save(updates):
            saved_updates.update(updates)

        with patch.object(webui_app, "_save_desk_settings", side_effect=fake_save):
            bad = self.client.post("/api/outreach/website", json={"website": "example.com"})
            self.assertEqual(bad.status_code, 400)

            bad2 = self.client.post("/api/outreach/website", json={"website": "bad site.com"})
            self.assertEqual(bad2.status_code, 400)

            good = self.client.post("/api/outreach/website", json={"website": "https://allbydevoll.com/"})
            self.assertEqual(good.status_code, 200)
            payload = good.get_json()
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["website"], "https://allbydevoll.com")
            self.assertEqual(saved_updates.get("OUTREACH_WEBSITE"), "allbydevoll.com")
            self.assertEqual(webui_app.OUTREACH_IDENTITY["website"], "allbydevoll.com")
            self.assertEqual(llm_writer.OUTREACH_IDENTITY["website"], "allbydevoll.com")
            self.assertEqual(llm_writer._website_url(), "https://allbydevoll.com")

    def test_autopilot_start_and_stop_toggle_settings_timer_and_process(self):
        store_settings = {
            "SMTP_EMAIL": "allbydevoll@gmail.com",
            "SMTP_APP_PASSWORD": "app-password-1234",
            "OUTREACH_WEBSITE": "allbydevoll.com",
            "OUTREACH_AUTOSEND_ENABLED": "0",
        }
        sys_calls = []
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None

        def fake_save(updates):
            store_settings.update(updates)

        def fake_sys(*args):
            sys_calls.append(args)
            return True, "active"

        def fake_launch(cmd, label, kind="job"):
            with webui_app._run["lock"]:
                webui_app._run["proc"] = fake_proc
                webui_app._run["done"] = False
                webui_app._run["kind"] = kind
                webui_app._run["label"] = label
            return webui_app.jsonify({"ok": True, "command": label})

        with (
            patch.object(webui_app, "_load_desk_settings", side_effect=lambda: dict(store_settings)),
            patch.object(webui_app, "_save_desk_settings", side_effect=fake_save),
            patch.object(webui_app, "_systemctl_user", side_effect=fake_sys),
            patch.object(webui_app, "_launch", side_effect=fake_launch) as mock_launch,
            patch.object(webui_app, "IDENTITY_IS_PLACEHOLDER", False),
        ):
            # Start autopilot
            r_start = self.client.post("/api/outreach/autopilot/start")
            self.assertEqual(r_start.status_code, 200)
            data = r_start.get_json()
            self.assertTrue(data["ok"])
            self.assertTrue(data["enabled"])
            self.assertTrue(data["started_now"])
            self.assertEqual(store_settings["OUTREACH_AUTOSEND_ENABLED"], "1")
            self.assertEqual(store_settings["OUTREACH_DISCOVERY_ENABLED"], "1")
            self.assertIn(("enable", "--now", "el-grande-outreach-send.timer"), sys_calls)
            self.assertTrue(mock_launch.called)
            self.assertIn("automatic_sender.py", mock_launch.call_args.args[0])

            # Status reports running
            r_stat = self.client.get("/api/outreach/autopilot/status")
            self.assertEqual(r_stat.status_code, 200)
            st = r_stat.get_json()
            self.assertTrue(st["enabled"])
            self.assertTrue(st["running_now"])
            self.assertEqual(st["website"], "https://allbydevoll.com")

            # Stop autopilot
            r_stop = self.client.post("/api/outreach/autopilot/stop")
            self.assertEqual(r_stop.status_code, 200)
            stop_data = r_stop.get_json()
            self.assertTrue(stop_data["ok"])
            self.assertFalse(stop_data["enabled"])
            self.assertEqual(store_settings["OUTREACH_AUTOSEND_ENABLED"], "0")
            self.assertIn(("disable", "--now", "el-grande-outreach-send.timer"), sys_calls)
            self.assertIn(("stop", "el-grande-outreach-send.service"), sys_calls)
            fake_proc.terminate.assert_called_once()

    def test_prospects_page_renders_start_stop_and_website_controls(self):
        with (
            patch("webui.prospects.store.connect") as mock_conn,
            patch("webui.prospects.store.initial_contacts", return_value=[]),
            patch("webui.prospects.store.prospect_pipeline_summary", return_value={}),
            patch("webui.prospects.store.recent_discovery_runs", return_value=[]),
        ):
            mock_conn.return_value.__enter__.return_value = MagicMock()
            resp = self.client.get("/prospects")
            self.assertEqual(resp.status_code, 200)
            body = resp.get_data(as_text=True)
            self.assertIn("autopilot-start-btn", body)
            self.assertIn("autopilot-stop-btn", body)
            self.assertIn("Start Autopilot", body)
            self.assertIn("Stop Autopilot", body)
            self.assertIn("business-website-input", body)
            self.assertIn("Save website link", body)
            self.assertIn("email-logo-file", body)
            self.assertIn("Upload logo (PNG)", body)


    def test_upload_and_remove_logo_in_prospects(self):
        import io
        import tempfile
        import types

        with tempfile.TemporaryDirectory() as tmp:
            saved_path = Path(tmp) / "logo.png"
            fake_mod = types.SimpleNamespace(
                save_logo=lambda raw: (saved_path.write_bytes(raw), saved_path)[1],
                remove_logo=lambda: saved_path.unlink(missing_ok=True),
            )
            png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
            with patch.dict(sys.modules, {"office_settings": fake_mod}):
                bad = self.client.post("/api/outreach/logo")
                self.assertEqual(bad.status_code, 400)

                up = self.client.post(
                    "/api/outreach/logo",
                    data={"file": (io.BytesIO(png_bytes), "mylogo.png")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(up.status_code, 200)
                self.assertTrue(up.get_json()["has_custom_logo"])
                self.assertTrue(saved_path.is_file())
                self.assertEqual(os.environ.get("OUTREACH_LOGO_PATH"), str(saved_path))

                rm = self.client.post("/api/outreach/logo/remove")
                self.assertEqual(rm.status_code, 200)
                self.assertFalse(rm.get_json()["has_custom_logo"])
                self.assertFalse(saved_path.exists())
                self.assertEqual(os.environ.get("OUTREACH_LOGO_PATH"), "")


if __name__ == "__main__":
    unittest.main()
