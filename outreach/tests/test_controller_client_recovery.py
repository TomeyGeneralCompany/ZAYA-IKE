"""Transport recovery and actionable diagnostics for the local Qwen controller."""
import io
import json
import os
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

def _ensure_controller_client_path() -> None:
    import sys
    from pathlib import Path
    here = Path(__file__).resolve()
    for parent in (*here.parents, Path("/opt/el-grande")):
        candidate = parent / "integrations" / "all_by_devoll"
        if (candidate / "controller_client.py").is_file():
            text = str(candidate)
            if text not in sys.path:
                sys.path.insert(0, text)
            break

_ensure_controller_client_path()
import controller_client


class ControllerClientRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "EL_GRANDE_CONTROLLER_URL": "http://127.0.0.1:8766",
            "EL_GRANDE_CONTROLLER_TOKEN": "t" * 48,
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_automatic_task_id_tracks_the_complete_request(self):
        with patch.object(controller_client, "_advance_once", return_value={
                "stage": "COMPLETE", "result": {"text": "paragraph"}}) as advance:
            common = {
                "service": "outlead",
                "operation": "write_outreach_tailored_benefit",
                "system_prompt": "Write one paragraph",
                "source_text": "verified facts A",
                "output_schema": {"type": "object", "properties": {"text": {"type": "string"}}},
                "max_output_tokens": 1024,
                "paragraph_plan": {"/text": {"count": 1}},
                "prefilled_facts": [{"quote": "verified facts A", "fact": "A"}],
            }
            controller_client.complete_json(**common)
            controller_client.complete_json(**common)
            controller_client.complete_json(**{**common, "source_text": "verified facts B"})

        payloads = [call.args[1] for call in advance.call_args_list]
        self.assertEqual(len(payloads), 3)
        self.assertEqual(payloads[0]["task_id"], payloads[1]["task_id"])
        self.assertNotEqual(payloads[0]["task_id"], payloads[2]["task_id"])
        self.assertEqual(
            payloads[0]["task_id"],
            "outlead:" + __import__("hashlib").sha256(
                json.dumps({key: value for key, value in payloads[0].items()
                            if key != "task_id"}, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":")).encode()).hexdigest(),
        )

    def test_transient_connection_failure_retries_same_idempotent_task(self):
        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.close()

        response = Response(json.dumps({
            "stage": "COMPLETE",
            "result": {"text": "paragraph"},
        }).encode())
        transient = URLError(ConnectionRefusedError("connection refused"))
        with patch.object(controller_client.urllib.request, "urlopen",
                          side_effect=[transient, response]) as request:
            with patch.object(controller_client.time, "sleep") as sleep:
                result = controller_client.complete_json(
                    service="outlead", operation="write_outreach_tailored_benefit",
                    system_prompt="Write one paragraph", source_text="bounded facts",
                    output_schema={"type": "object"}, task_id="test:stable-id",
                )

        self.assertEqual(result, {"text": "paragraph"})
        self.assertEqual(request.call_count, 2)
        self.assertEqual(sleep.call_count, 1)
        self.assertIn("test:stable-id", request.call_args_list[0].args[0].data.decode())
        self.assertIn("test:stable-id", request.call_args_list[1].args[0].data.decode())

    def test_active_identical_checkpoint_waits_and_resumes_instead_of_failing(self):
        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.close()

        def busy_response():
            return HTTPError(
                "http://127.0.0.1:8766/v1/tasks", 422, "Unprocessable Entity", {},
                io.BytesIO(b'{"error":"Task is already being advanced"}'),
            )

        completed = Response(json.dumps({
            "stage": "COMPLETE", "result": {"text": "paragraph"},
        }).encode())
        with patch.object(controller_client.urllib.request, "urlopen",
                           side_effect=[busy_response(), busy_response(), busy_response(), completed]) as request:
            with patch.object(controller_client.time, "sleep") as sleep:
                result = controller_client.complete_json(
                    service="outlead", operation="write_outreach_tailored_benefit",
                    system_prompt="Write one paragraph", source_text="bounded facts",
                    output_schema={"type": "object"}, task_id="test:concurrent-task",
                )

        self.assertEqual(result, {"text": "paragraph"})
        self.assertEqual(request.call_count, 4)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.5, 1.0, 2.0])
        self.assertEqual(
            [json.loads(call.args[0].data)["task_id"] for call in request.call_args_list],
            ["test:concurrent-task"] * 4,
        )

    def test_controller_503_waits_for_local_ollama_restart_and_resumes_same_task(self):
        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.close()

        unavailable = HTTPError(
            "http://127.0.0.1:8766/v1/tasks", 503, "Service Unavailable", {},
            io.BytesIO(b'{"error":"Local Qwen request failed (connection reset); checkpoint retained"}'),
        )
        response = Response(json.dumps({
            "stage": "COMPLETE", "result": {"text": "resumed paragraph"},
        }).encode())
        with patch.object(controller_client.urllib.request, "urlopen",
                          side_effect=[unavailable] * 4 + [response]) as request:
            with patch.object(controller_client.time, "sleep") as sleep:
                result = controller_client.complete_json(
                    service="outlead", operation="write_outreach_tailored_benefit",
                    system_prompt="Write one paragraph", source_text="bounded facts",
                    output_schema={"type": "object"}, task_id="test:resume-503",
                )

        self.assertEqual(result, {"text": "resumed paragraph"})
        self.assertEqual(request.call_count, 5)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2, 4, 8])
        self.assertEqual(
            [json.loads(call.args[0].data)["task_id"] for call in request.call_args_list],
            ["test:resume-503"] * 5,
        )

    def test_nontransient_controller_response_surfaces_status_and_body(self):
        error = HTTPError(
            "http://127.0.0.1:8766/v1/tasks", 400, "Bad Request",
            {}, io.BytesIO(b'{"error":"Configure controller token"}'),
        )
        with patch.object(controller_client.urllib.request, "urlopen",
                          side_effect=error) as request:
            with self.assertRaisesRegex(
                    controller_client.ControllerUnavailable,
                    r"HTTP 400.*Configure controller token"):
                controller_client.complete_json(
                    service="outlead", operation="write_outreach_tailored_benefit",
                    system_prompt="Write one paragraph", source_text="bounded facts",
                    output_schema={"type": "object"}, task_id="test:rejected",
                )
        self.assertEqual(request.call_count, 1)

    def test_qwen_stage_gate_422_retries_same_checkpointed_unit(self):
        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.close()

        stage_rejected = HTTPError(
            "http://127.0.0.1:8766/v1/tasks", 422, "Unprocessable Entity", {},
            io.BytesIO(b'{"error":"Paragraph gate rejected multiple paragraphs; unit cursor retained"}'),
        )
        response = Response(json.dumps({
            "stage": "COMPLETE", "result": {"text": "A corrected paragraph."},
        }).encode())
        with patch.object(controller_client.urllib.request, "urlopen",
                          side_effect=[stage_rejected, response]) as request:
            with patch.object(controller_client.time, "sleep") as sleep:
                result = controller_client.complete_json(
                    service="outlead", operation="write_outreach_tailored_benefit",
                    system_prompt="Write one paragraph", source_text="bounded facts",
                    output_schema={"type": "object"}, task_id="test:retry-stage-gate",
                )

        self.assertEqual(result, {"text": "A corrected paragraph."})
        self.assertEqual(request.call_count, 2)
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual(
            [json.loads(call.args[0].data)["task_id"] for call in request.call_args_list],
            ["test:retry-stage-gate", "test:retry-stage-gate"],
        )

    def test_health_protocol_and_authentication(self):
        opener = unittest.mock.Mock()
        opener.open.return_value = io.BytesIO(b'{"ok":true,"model":"qwen3:4b","protocol_version":1}')
        with patch.object(controller_client.urllib.request, "build_opener", return_value=opener):
            self.assertTrue(controller_client.controller_health()["ok"])
        opener.open.side_effect = HTTPError("http://127.0.0.1:8766/health", 401, "Unauthorized", {}, io.BytesIO(b'{}'))
        with patch.object(controller_client.urllib.request, "build_opener", return_value=opener):
            with self.assertRaisesRegex(controller_client.ControllerUnavailable, "HTTP 401"):
                controller_client.controller_health()

    def test_health_retries_connection_and_rejects_old_protocol(self):
        opener = unittest.mock.Mock()
        opener.open.side_effect = [URLError("connection refused"), io.BytesIO(b'{"ok":true,"model":"qwen3:4b"}')]
        with patch.object(controller_client.urllib.request, "build_opener", return_value=opener), patch.object(controller_client.time, "sleep"):
            with self.assertRaisesRegex(controller_client.ControllerUnavailable, "protocol mismatch"):
                controller_client.controller_health()
        self.assertEqual(opener.open.call_count, 2)


if __name__ == "__main__":
    unittest.main()
