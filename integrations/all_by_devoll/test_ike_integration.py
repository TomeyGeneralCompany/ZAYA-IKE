"""End-to-end tests verifying ZAYA-IKE controller & Studio bridge running against IKE."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
OUTREACH_DIR = HERE.parents[1] / "outreach"
for p in (str(HERE), str(OUTREACH_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import ike_runtime
import qwen_controller as controller
from studio import llm_bridge


class TestZayaIkeIntegration(unittest.TestCase):
    def test_defaults_target_ike_sovereign_bridge(self):
        self.assertEqual(controller.MODEL, "ike-sovereign:latest")
        self.assertIn("11435", controller.OLLAMA_URL)
        self.assertGreaterEqual(controller.NUM_CTX, 4096)
        self.assertEqual(controller.READ_CHUNK_BYTES, 2400)

    def test_build_bridge_command_pins_cpu_threads_and_int8(self):
        with tempfile.TemporaryDirectory() as td:
            fake_model = Path(td) / "ike-sovereign.ike"
            fake_model.write_bytes(b"IKE2")
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("IKE_CPU_THREADS", None)
                cmd, _env = ike_runtime.build_bridge_command(model_path=fake_model)
            self.assertIn("--int8", cmd)
            self.assertIn("--threads", cmd)
            self.assertEqual(cmd[cmd.index("--threads") + 1], "0")

            with patch.dict(os.environ, {"IKE_CPU_THREADS": "4"}, clear=False):
                cmd4, env4 = ike_runtime.build_bridge_command(model_path=fake_model)
            self.assertEqual(cmd4[cmd4.index("--threads") + 1], "4")
            self.assertEqual(env4.get("OMP_NUM_THREADS"), "4")

    def test_build_bridge_command_supports_4bit_gguf_and_control_vector(self):
        with tempfile.TemporaryDirectory() as td:
            fake_gguf = Path(td) / "ike-sovereign-q4_k_m.gguf"
            fake_gguf.write_bytes(b"GGUF")
            fake_cv = Path(td) / "ike-steer.gguf"
            fake_cv.write_bytes(b"GGUF")
            with patch.dict(os.environ, {"IKE_CONTROL_VECTOR": str(fake_cv)}, clear=False):
                cmd, _env = ike_runtime.build_bridge_command(model_path=fake_gguf, int8=True)
            # GGUF is already 4-bit quantized, so --int8 is omitted and --control-vector is forwarded
            self.assertNotIn("--int8", cmd)
            self.assertIn("--control-vector", cmd)
            self.assertEqual(cmd[cmd.index("--control-vector") + 1], str(fake_cv.resolve()))

    def test_build_bridge_command_forwards_knn_store_and_knowledge_db(self):
        with tempfile.TemporaryDirectory() as td:
            fake_ike = Path(td) / "ike-sovereign.ike"
            fake_ike.write_bytes(b"IKE2")
            fake_knn = Path(td) / "mem.iknn"
            fake_knn.write_bytes(b"IKNN")
            fake_kb = Path(td) / "kg.db"
            fake_kb.write_bytes(b"")
            with patch.dict(
                os.environ,
                {"IKE_KNN_STORE": str(fake_knn), "IKE_KNOWLEDGE_DB": str(fake_kb)},
                clear=False,
            ):
                cmd, _env = ike_runtime.build_bridge_command(model_path=fake_ike)
            self.assertIn("--knn-store", cmd)
            self.assertEqual(cmd[cmd.index("--knn-store") + 1], str(fake_knn.resolve()))
            self.assertIn("--knowledge-db", cmd)
            self.assertEqual(cmd[cmd.index("--knowledge-db") + 1], str(fake_kb.resolve()))

    def test_end_to_end_controller_and_studio_against_live_ike_bridge(self):
        # Load IKE's real zaya_bridge server when IKE repo is available
        try:
            from ancestor.zaya_bridge import create_bridge_server
        except ImportError:
            self.skipTest("IKE repository not on PYTHONPATH")

        source_text = (
            "North Harbor Marine operates 110 wet slips and a heated boat storage yard in Manistee County. "
            "Their shop crew manages crane haul-outs and seasonal winterization every autumn."
        )

        # Simulate a small CPU model:
        # - On READ stage, emit imperfect prose (forcing IKE's verbatim fallback to save the gate!)
        # - On WRITE / Studio calls, emit clean grounded prose / JSON
        def _small_ike_runtime(prompt: str) -> str:
            low = prompt.lower()
            if "read stage:" in low:
                # Deliberately return broken prose so IKE verbatim READ recovery proves itself
                return "North Harbor Marine has wet slips and crane haul-outs."
            if "recommended" in low and '"type":"boolean"' in low:
                return json.dumps({"value": True, "evidence": ["c1f1"]})
            if "recommended" in low and "value" in low:
                return "true"
            return "North Harbor Marine runs 110 wet slips and seasonal crane haul-outs in Manistee County."

        server = create_bridge_server(
            _small_ike_runtime,
            host="127.0.0.1",
            port=0,
            model_label="ike-sovereign.ike",
            context_length=4096,
        )
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()

        try:
            with tempfile.TemporaryDirectory() as td:
                db_path = Path(td) / "zaya-ike-controller.sqlite3"
                with (
                    patch.object(controller, "DB_PATH", db_path),
                    patch.object(controller, "OLLAMA_URL", f"{base}/api/chat"),
                    patch.object(controller, "MODEL", "ike-sovereign:latest"),
                    patch.dict(os.environ, {"IKE_URL": base}, clear=False),
                ):
                    # 1. Live health checks
                    h = controller.health()
                    self.assertTrue(h["ok"])
                    self.assertEqual(h["model"], "ike-sovereign:latest")
                    self.assertEqual(h["backend"], "ike-sovereign")

                    ist = ike_runtime.ike_status(timeout=3.0)
                    self.assertTrue(ist["running"])
                    self.assertIn("ike-sovereign:latest", ist["models"])

                    # 2. Full READ -> WRITE -> REVIEW controller task against live IKE bridge!
                    controller.init_db()
                    req = controller.TaskRequest(
                        task_id="zaya-ike-e2e-1",
                        service="outlead",
                        operation="prospect_summary",
                        system_prompt="Summarize the marina's local operations using only verified source facts.",
                        source_text=source_text,
                        output_schema={
                            "type": "object",
                            "required": ["summary", "recommended"],
                            "additionalProperties": False,
                            "properties": {
                                "summary": {"type": "string", "minLength": 10},
                                "recommended": {"type": "boolean"},
                            },
                        },
                        max_output_tokens=256,
                    )
                    ctrl = controller.QwenController()
                    state = {}
                    for _ in range(10):
                        state = ctrl.advance(req)
                        if state.get("stage") == "COMPLETE":
                            break
                    self.assertEqual(state.get("stage"), "COMPLETE", state)
                    output = state.get("result") or {}
                    self.assertEqual(output.get("recommended"), True)
                    self.assertIn("North Harbor Marine", output.get("summary", ""))

                    # 3. Studio llm_bridge auto-selects IKE first
                    st = llm_bridge.llm_status()
                    self.assertTrue(st["ready"])
                    self.assertEqual(st["active_backend"], "ike")
                    self.assertIn("ike-sovereign:latest", st["ike_models"])

                    prose = llm_bridge.generate_text(
                        system="Write a short local marina summary.",
                        user="Describe North Harbor Marine.",
                        task="book",
                        max_tokens=160,
                    )
                    self.assertIn("North Harbor Marine", prose)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
