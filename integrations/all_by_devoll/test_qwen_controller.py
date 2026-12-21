"""Stage-gating, checkpoint, and schema checks for the local Qwen controller."""
import io
import json
import os
import fcntl
import threading
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import qwen_controller as controller


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "controller.sqlite3"
        self.db_patch = patch.object(controller, "DB_PATH", self.db)
        self.db_patch.start()
        controller.init_db()

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_reads_chunks_then_writes_one_paragraph_per_gate(self):
        schema = {"type": "object", "properties": {"body": {
            "type": "string", "minLength": 1}}, "required": ["body"],
            "additionalProperties": False}
        request = controller.TaskRequest(
            task_id="test:chunk-gates", service="outlead", operation="draft",
            system_prompt="Write only from the provided source.",
            source_text="A" * (controller.READ_CHUNK_BYTES + 1),
            output_schema=schema, paragraph_plan={"/body": {"count": 2}})
        calls = []

        def fake_infer(system, user, active_schema, max_tokens):
            calls.append((system, user, active_schema, max_tokens))
            if "READ stage" in system:
                import re
                chunk = user.split("Source chunk ", 1)[1].split("\n", 1)[1]
                quote = chunk[:min(80, len(chunk))]
                return {"facts": [{"quote": quote, "fact": "Source fact from current chunk."}]}
            evidence_ids = active_schema["properties"]["evidence"]["items"].get("enum", [])
            return {"value": "A verified short paragraph.", "evidence": evidence_ids[:1]}

        with patch.object(controller, "_infer", side_effect=fake_infer):
            result = controller.QwenController().run(request)

        self.assertEqual(result["stage"], "COMPLETE")
        self.assertEqual(result["result"]["body"],
                         "A verified short paragraph.\n\nA verified short paragraph.")
        self.assertEqual(len(calls), 4)
        self.assertEqual(sum("READ stage" in call[0] for call in calls), 2)
        self.assertEqual(sum("WRITE stage" in call[0] for call in calls), 2)
        self.assertTrue(all('"quote"' in call[1] for call in calls if "WRITE stage" in call[0]))

    def test_outreach_controller_evidence_skips_model_read_and_starts_write(self):
        schema = {"type": "object", "properties": {"answer": {
            "type": "string", "minLength": 1}}, "required": ["answer"],
            "additionalProperties": False}
        quote = 'The website says "roof repair" and emergency storm work are available.'
        source = json.dumps({"verified_website_quotes": [{
            "quote": quote, "claim": "The site offers roofing services."}]})
        request = controller.TaskRequest(
            task_id="test:controller-pre-read", service="outlead", operation="draft",
            system_prompt="Write only from the supplied controller evidence.",
            source_text=source, output_schema=schema,
            prefilled_facts=[{"quote": quote,
                              "fact": "The site offers roofing services."}])

        initial = controller.QwenController()
        initial.create(request)
        state = initial.status(request.task_id)
        self.assertEqual(state["stage"], "WRITE")
        self.assertEqual(state["read_cursor"], state["read_total"])

        calls = []
        def fake_infer(system, user, active_schema, max_tokens):
            calls.append(system)
            evidence_ids = active_schema["properties"]["evidence"]["items"]["enum"]
            return {"value": "A short supported answer.", "evidence": evidence_ids}

        with patch.object(controller, "_infer", side_effect=fake_infer):
            result = controller.QwenController().run(request)

        self.assertEqual(result["stage"], "COMPLETE")
        self.assertEqual(len(calls), 1)
        self.assertIn("WRITE stage", calls[0])
        self.assertNotIn("READ stage", calls[0])
        with controller._connect() as con:
            events = con.execute(
                "SELECT event FROM qwen_controller_events WHERE task_id=? AND stage='READ'",
                (request.task_id,)).fetchall()
        self.assertEqual([row["event"] for row in events], ["controller_accepted"])

    def test_benefit_paragraph_uses_plain_text_and_controller_attaches_evidence(self):
        quote = "Our fleet includes 12 service trucks."
        schema = {"type": "object", "properties": {"body": {
            "type": "string", "minLength": 1}}, "required": ["body"],
            "additionalProperties": False}
        request = controller.TaskRequest(
            task_id="test:plain-benefit", service="outlead",
            operation="write_outreach_tailored_benefit",
            system_prompt="Write one supported benefit paragraph.",
            source_text=json.dumps({"quote": quote}), output_schema=schema,
            max_output_tokens=256, paragraph_plan={"/body": {"count": 1}},
            prefilled_facts=[{"quote": quote, "fact": "The fleet includes 12 service trucks."}])

        with patch.object(controller, "_infer_text",
                          return_value="Your fleet of 12 trucks could benefit from vehicle maintenance.") as plain_infer, \
             patch.object(controller, "_infer") as json_infer:
            result = controller.QwenController().run(request)

        self.assertEqual(result["stage"], "COMPLETE")
        self.assertIn("12 trucks", result["result"]["body"])
        plain_infer.assert_called_once()
        json_infer.assert_not_called()
        with controller._connect() as con:
            evidence = json.loads(con.execute(
                "SELECT unit_evidence_json FROM qwen_controller_tasks WHERE task_id=?",
                (request.task_id,)).fetchone()[0])
        self.assertEqual(evidence, [{"unit_index": 0, "evidence": ["c1f1"]}])

    def test_outreach_retains_ranked_evidence_in_compact_context(self):
        quotes = [f"Source line {i} " + chr(97 + i) * 220 for i in range(5)]
        request = controller.TaskRequest(
            task_id="test:compact-evidence", service="outlead",
            operation="write_outreach_tailored_benefit",
            system_prompt="Write a benefit paragraph. " + "style " * 75,
            source_text=json.dumps({"notes": quotes}),
            output_schema={"type": "object", "properties": {"text": {"type": "string"}},
                           "required": ["text"], "additionalProperties": False},
            max_output_tokens=256, paragraph_plan={"/text": {"count": 1}},
            prefilled_facts=[{"quote": quote, "fact": "Verified website detail."}
                             for quote in quotes])
        with patch.object(controller, "_infer_text", return_value="A benefit.") as infer:
            state = controller.QwenController().advance(request)

        system, user, output_tokens = infer.call_args.args
        used_quotes = [quote for quote in quotes if quote in user]
        self.assertEqual(state["stage"], "REVIEW")
        self.assertGreater(len(used_quotes), 0)
        self.assertLess(len(used_quotes), len(quotes))
        self.assertLessEqual(
            len((system + user + "/no_think\n\n/no_think").encode()) +
            output_tokens + controller.PROMPT_OVERHEAD_BYTES,
            controller.OUTREACH_COMPACT_CONTEXT)

    def test_plain_text_inference_omits_format_and_json_recovery(self):
        chunks = [
            {"message": {"thinking": "hidden"}, "done": False},
            {"message": {"content": "A single local "}, "done": False},
            {"message": {"content": "service paragraph."}, "done": False},
            {"message": {"content": ""}, "done": True, "done_reason": "stop"},
        ]
        response = io.BytesIO(b"".join(json.dumps(chunk).encode() + b"\n" for chunk in chunks))
        with patch.object(controller, "_loaded_model_context", return_value=None), \
             patch.object(controller, "_ollama_endpoint",
                           return_value="http://127.0.0.1:11434/api/chat"), \
             patch.object(controller.urllib.request, "urlopen", return_value=response) as urlopen:
            result = controller._infer_text("Write one paragraph.", "Use these facts.", 256)

        self.assertEqual(result, "A single local service paragraph.")
        self.assertEqual(urlopen.call_count, 1)
        self.assertGreater(urlopen.call_args.kwargs["timeout"], 0)
        self.assertLessEqual(urlopen.call_args.kwargs["timeout"], 600)
        sent = json.loads(urlopen.call_args.args[0].data)
        self.assertNotIn("format", sent)
        self.assertTrue(sent["stream"])
        self.assertEqual(sent["options"]["num_ctx"], min(2048, controller.NUM_CTX))
        self.assertEqual(sent["options"]["num_predict"], 256)

    def test_plain_text_rejects_partial_stream_without_completion(self):
        response = io.BytesIO(b'{"message":{"content":"partial"},"done":false}\n')
        with patch.object(controller.urllib.request, "urlopen", return_value=response):
            with self.assertRaisesRegex(controller.TransientControllerError, "stream closed"):
                controller._infer_text("Write one paragraph.", "Use these facts.", 256)

    def test_model_gate_has_a_separate_queue_budget_and_releases_os_lock(self):
        lock_path = controller._ollama_lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+") as held_lock:
            fcntl.flock(held_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(controller, "OLLAMA_QUEUE_TIMEOUT_SECONDS", 0.05), \
                 patch.object(controller.urllib.request, "urlopen") as urlopen:
                with self.assertRaisesRegex(controller.TransientControllerError, "queue timed out"):
                    with controller._ollama_slot("test paragraph"):
                        self.fail("Inference acquired a slot already held by another descriptor")
                urlopen.assert_not_called()
            fcntl.flock(held_lock.fileno(), fcntl.LOCK_UN)

        response = io.BytesIO(json.dumps({"message": {"content": "done"},
                                          "eval_count": 7}).encode())
        with patch.object(controller.urllib.request, "urlopen", return_value=response) as urlopen:
            with controller._ollama_slot("test paragraph") as deadline:
                body = controller._post_ollama_json(
                    "http://127.0.0.1:11434/api/chat", {"model": "qwen3:4b"},
                    label="test paragraph", deadline=deadline)
        self.assertEqual(body["eval_count"], 7)
        self.assertGreater(urlopen.call_args.kwargs["timeout"], 0)
        self.assertLessEqual(urlopen.call_args.kwargs["timeout"], 600)

    def test_preview_retries_length_at_full_limit_in_same_slot(self):
        short = {"message": {"content": "This output was cut"}, "done_reason": "length"}
        full = {"message": {"content": "This paragraph completed."}, "done_reason": "stop"}
        limits = []

        def respond(_endpoint, payload, *, label, deadline, **_kwargs):
            limits.append((payload["options"]["num_predict"], deadline))
            return short if len(limits) == 1 else full

        with patch.object(controller, "OUTREACH_FIRST_PASS_TOKENS", 160), \
             patch.object(controller, "_post_ollama_json", side_effect=respond):
            result = controller._infer_text("Write one paragraph.", "Use these facts.", 256)

        self.assertEqual(result, "This paragraph completed.")
        self.assertEqual([limit for limit, _ in limits], [160, 256])
        self.assertEqual(limits[0][1], limits[1][1])

    def test_json_repair_only_gets_the_time_remaining(self):
        schema = {"type": "object", "properties": {"answer": {"type": "string"}},
                  "required": ["answer"], "additionalProperties": False}
        clock = [0]
        timeouts = []

        def respond(_request, *, timeout):
            timeouts.append(timeout)
            if len(timeouts) == 1:
                clock[0] = 550
                content = "unusable"
            else:
                content = '{"answer":"repaired"}'
            return io.BytesIO(json.dumps({"message": {"content": content}}).encode())

        with patch.object(controller.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(controller.urllib.request, "urlopen", side_effect=respond):
            result = controller._infer("Return JSON.", "One answer.", schema, 64)

        self.assertEqual(result, {"answer": "repaired"})
        self.assertEqual(timeouts, [600, 50])

    def test_inference_releases_sqlite_but_keeps_the_task_lease(self):
        schema = {"type": "object", "properties": {"answer": {"type": "string"}},
                  "required": ["answer"], "additionalProperties": False}
        request = controller.TaskRequest(
            task_id="test:running", service="el_grande", operation="estimate",
            system_prompt="Return a short answer.", source_text="", output_schema=schema)
        other = controller.TaskRequest(
            task_id="test:other", service="el_grande", operation="estimate",
            system_prompt="Return a short answer.", source_text="", output_schema=schema)
        instance = controller.QwenController()
        instance.create(other)

        def respond(*args):
            with controller._connect() as con:
                con.execute("PRAGMA busy_timeout=0")
                con.execute("UPDATE qwen_controller_tasks SET updated_at=1 WHERE task_id=?",
                            (other.task_id,))
            with self.assertRaisesRegex(controller.ControllerError, "already being advanced"):
                instance._claim(request.task_id)
            return {"value": "ok", "evidence": []}

        with patch.object(controller, "_infer", side_effect=respond):
            self.assertEqual(instance.advance(request)["stage"], "REVIEW")

    def test_inference_cannot_commit_after_losing_its_lease(self):
        schema = {"type": "object", "properties": {"answer": {"type": "string"}},
                  "required": ["answer"], "additionalProperties": False}
        request = controller.TaskRequest(
            task_id="test:lost-lease", service="el_grande", operation="estimate",
            system_prompt="Return a short answer.", source_text="", output_schema=schema)
        instance = controller.QwenController()

        def respond(*args):
            with controller._connect() as con:
                con.execute("UPDATE qwen_controller_tasks SET lease_until=0 WHERE task_id=?",
                            (request.task_id,))
            return {"value": "stale", "evidence": []}

        with patch.object(controller, "_infer", side_effect=respond):
            with self.assertRaisesRegex(controller.TransientControllerError, "result discarded"):
                instance.advance(request)

        self.assertEqual(instance.status(request.task_id)["stage"], "WRITE")

    def test_plain_text_timeout_keeps_the_current_write_checkpoint_for_retry(self):
        quote = "Our business serves local customers."
        request = controller.TaskRequest(
            task_id="test:plain-timeout-resume", service="outlead",
            operation="write_outreach_tailored_benefit",
            system_prompt="Write one short benefit paragraph.",
            source_text=json.dumps({"quote": quote}),
            output_schema={"type": "object", "properties": {
                "body": {"type": "string", "minLength": 1}},
                "required": ["body"], "additionalProperties": False},
            max_output_tokens=256, paragraph_plan={"/body": {"count": 1}},
            prefilled_facts=[{"quote": quote, "fact": "The business serves local customers."}])

        with patch.object(controller, "_infer_text",
                          side_effect=controller.TransientControllerError("request timed out")):
            with self.assertRaisesRegex(controller.TransientControllerError, "timed out"):
                controller.QwenController().advance(request)

        checkpoint = controller.QwenController().status(request.task_id)
        self.assertEqual(checkpoint["stage"], "WRITE")
        self.assertEqual(checkpoint["unit_cursor"], 0)
        with controller._connect() as con:
            row = con.execute(
                "SELECT read_cursor,pending_json FROM qwen_controller_tasks WHERE task_id=?",
                (request.task_id,)).fetchone()
        self.assertEqual(row["read_cursor"], checkpoint["read_total"])
        self.assertEqual(json.loads(row["pending_json"]), {})

        with patch.object(controller, "_infer_text", return_value="For your business, scheduled pickup could simplify routine waste removal.") as retry:
            result = controller.QwenController().run(request)
        self.assertEqual(result["stage"], "COMPLETE")
        self.assertIn("scheduled pickup", result["result"]["body"])
        retry.assert_called_once()

    def test_reclaims_orphaned_lease_from_a_previous_controller_instance(self):
        schema = {"type": "object", "properties": {"answer": {"type": "string"}},
                  "required": ["answer"], "additionalProperties": False}
        request = controller.TaskRequest(
            task_id="test:orphaned-lease", service="el_grande", operation="estimate",
            system_prompt="Return a short answer.", source_text="", output_schema=schema)
        instance = controller.QwenController()
        instance.create(request)
        with controller._connect() as con:
            con.execute(
                "UPDATE qwen_controller_tasks SET lease_owner=?,lease_until=? WHERE task_id=?",
                ("old-controller-worker", time.time() + 600, request.task_id))

        with patch.object(controller, "_infer", return_value={"value": "ok", "evidence": []}):
            result = instance.run(request)

        self.assertEqual(result["stage"], "COMPLETE")
        self.assertEqual(result["result"]["answer"], "ok")

    def test_live_controller_thread_keeps_its_task_lease(self):
        schema = {"type": "object", "properties": {"answer": {"type": "string"}},
                  "required": ["answer"], "additionalProperties": False}
        request = controller.TaskRequest(
            task_id="test:live-lease", service="el_grande", operation="estimate",
            system_prompt="Return a short answer.", source_text="", output_schema=schema)
        instance = controller.QwenController()
        instance.create(request)
        owner = (f"{os.getpid()}:{threading.get_ident()}:"
                 f"{controller._PROCESS_INSTANCE_ID}:active")
        with controller._connect() as con:
            con.execute(
                "UPDATE qwen_controller_tasks SET lease_owner=?,lease_until=? WHERE task_id=?",
                (owner, time.time() + 600, request.task_id))

        with self.assertRaisesRegex(controller.ControllerError, "already being advanced"):
            instance._claim(request.task_id)

    def test_paragraph_review_ignores_legacy_word_count_bounds(self):
        value = "Clear, concise benefit."
        schema = {"type": "object", "properties": {"text": {
            "type": "string", "minLength": 1}}, "required": ["text"],
            "additionalProperties": False}
        source = '{"quote":"Retail services and operating details."}'
        request = controller.TaskRequest(
            task_id="test:hyphenated-paragraph-count", service="outlead",
            operation="write_outreach_tailored_benefit",
            system_prompt="Write one supported paragraph.", source_text=source,
            output_schema=schema,
            # Ignore stale bounds persisted by earlier El Grande releases.
            paragraph_plan={"/text": {"count": 1, "min_words": 18, "max_words": 18}},
            prefilled_facts=[{"quote": "Retail services and operating details.",
                              "fact": "The site describes retail services."}])

        with patch.object(controller, "_infer_text", return_value=value):
            result = controller.QwenController().run(request)

        self.assertEqual(result["stage"], "COMPLETE")
        self.assertEqual(result["result"]["text"], value)

    def test_rejects_output_schema_violation(self):
        schema = {"type": "object", "properties": {"answer": {
            "type": "string", "minLength": 3}}, "required": ["answer"],
            "additionalProperties": False}
        request = controller.TaskRequest(
            task_id="test:schema", service="el_grande", operation="estimate",
            system_prompt="", source_text="", output_schema=schema)
        def invalid_infer(system, user, active_schema, max_tokens):
            self.assertFalse(controller._valid_value({"value": "x"}, active_schema))
            raise controller.ControllerError("active stage schema rejected output")

        with patch.object(controller, "_infer", side_effect=invalid_infer):
            with self.assertRaises(controller.ControllerError):
                controller.QwenController().run(request)
        state = controller.QwenController().status(request.task_id)
        self.assertEqual(state["stage"], "WRITE")
        self.assertEqual(state["unit_cursor"], 0)

    def test_exact_quote_gate_keeps_read_cursor_on_bad_evidence(self):
        request = controller.TaskRequest(
            task_id="test:bad-quote", service="el_grande", operation="estimate",
            system_prompt="", source_text="Customer reports a grinding noise.",
            output_schema={"type":"object","properties":{"answer":{"type":"string"}},
                           "required":["answer"],"additionalProperties":False})
        with patch.object(controller, "_infer", return_value={"facts":[{
                "quote":"This is not in the source.","fact":"unsupported"}]}):
            with self.assertRaisesRegex(controller.ControllerError, "exact-source"):
                controller.QwenController().run(request)
        state = controller.QwenController().status(request.task_id)
        self.assertEqual(state["stage"], "READ")
        self.assertEqual(state["read_cursor"], 0)

    def test_evidence_id_gate_keeps_write_cursor_on_unreferenced_output(self):
        schema = {"type":"object","properties":{"answer":{"type":"string"}},
                  "required":["answer"],"additionalProperties":False}
        request = controller.TaskRequest(
            task_id="test:missing-citation", service="el_grande", operation="estimate",
            system_prompt="", source_text="The vehicle makes a grinding noise.", output_schema=schema)
        def fake_infer(system, user, active_schema, max_tokens):
            if "READ stage" in system:
                chunk = user.split("\n", 1)[1]
                return {"facts":[{"quote":chunk,"fact":"Vehicle makes a grinding noise."}]}
            return {"value":"The source describes a grinding noise.","evidence":[]}

        with patch.object(controller, "_infer", side_effect=fake_infer):
            with self.assertRaisesRegex(controller.ControllerError, "evidence gate"):
                controller.QwenController().run(request)
        state = controller.QwenController().status(request.task_id)
        self.assertEqual(state["stage"], "BLOCKED")
        self.assertEqual(state["unit_cursor"], 0)

    def test_paragraph_gate_rejects_multiple_paragraphs_in_one_unit(self):
        request = controller.TaskRequest(
            task_id="test:one-paragraph", service="outlead", operation="draft",
            system_prompt="", source_text="The customer asked about a service visit.",
            output_schema={"type":"object","properties":{"body":{"type":"string"}},
                           "required":["body"],"additionalProperties":False},
            paragraph_plan={"/body":{"count":2}})
        def fake_infer(system, user, active_schema, max_tokens):
            if "READ stage" in system:
                quote = user.split("\n", 1)[1]
                return {"facts":[{"quote":quote,"fact":"Customer asked about a service visit."}]}
            evidence_ids = active_schema["properties"]["evidence"]["items"]["enum"]
            return {"value":"First paragraph.\n\nSecond paragraph.","evidence":evidence_ids[:1]}

        with patch.object(controller, "_infer", side_effect=fake_infer):
            with self.assertRaisesRegex(controller.ControllerError, "multiple paragraphs"):
                controller.QwenController().run(request)
        state = controller.QwenController().status(request.task_id)
        self.assertEqual(state["unit_cursor"], 0)

    def test_chunks_respect_utf8_byte_limit_without_losing_characters(self):
        source = "é🙂" * 5000
        chunks = controller._chunks(source)
        self.assertEqual("".join(chunks), source)
        self.assertTrue(all(len(chunk.encode("utf-8")) <= controller.READ_CHUNK_BYTES for chunk in chunks))

    def test_prompt_budget_rejects_overflow_before_network_call(self):
        with patch.object(controller, "NUM_CTX", 512), patch.object(controller.urllib.request, "urlopen") as urlopen:
            with self.assertRaisesRegex(controller.ControllerError, "context budget"):
                controller._infer("system", "x" * 300, {"type":"object"}, 300)
        urlopen.assert_not_called()

    def test_inference_sends_explicit_context_and_predict_limits(self):
        payload = {"message":{"content":"{\"answer\":\"ok\"}"}}
        schema = {"type":"object","properties":{"answer":{"type":"string"}},
                  "required":["answer"],"additionalProperties":False}
        with patch.object(controller, "_ollama_endpoint", return_value="http://127.0.0.1:11434/api/chat"), \
             patch.object(controller.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(payload).encode())) as urlopen:
            self.assertEqual(controller._infer("system", "user", schema, 100), {"answer":"ok"})
        sent = json.loads(urlopen.call_args.args[0].data)
        self.assertEqual(sent["options"]["num_ctx"], controller.NUM_CTX)
        self.assertEqual(sent["options"]["num_predict"], 100)
        self.assertEqual(sent["options"]["num_thread"], controller.NUM_THREADS)

    def test_older_ollama_schema_rejection_retries_in_json_mode(self):
        schema = {"type":"object","properties":{"answer":{"type":"string","minLength":2}},
                  "required":["answer"],"additionalProperties":False}
        rejected_schema = HTTPError(
            "http://127.0.0.1:11434/api/chat", 422, "Unprocessable Entity", {},
            io.BytesIO(b'{"error":"invalid format: expected json"}'))
        class Response(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *_):
                self.close()

        response = Response(b'{"message":{"content":"{\\"answer\\":\\"ok\\"}"}}')
        with patch.object(controller, "_ollama_endpoint",
                           return_value="http://127.0.0.1:11434/api/chat"), \
             patch.object(controller.urllib.request, "urlopen",
                          side_effect=[rejected_schema, response]) as urlopen:
            self.assertEqual(controller._infer("system", "user", schema, 100),
                             {"answer": "ok"})

        self.assertEqual(urlopen.call_count, 2)
        first = json.loads(urlopen.call_args_list[0].args[0].data)
        retry = json.loads(urlopen.call_args_list[1].args[0].data)
        self.assertEqual(first["format"], schema)
        self.assertEqual(retry["format"], "json")
        self.assertIn('"minLength":2', retry["messages"][0]["content"])

    def test_noncompatibility_ollama_http_error_exposes_status_and_body(self):
        error = HTTPError(
            "http://127.0.0.1:11434/api/chat", 500, "Server Error", {},
            io.BytesIO(b'{"error":"model runner exited"}'))
        schema = {"type":"object","properties":{"answer":{"type":"string"}},
                  "required":["answer"],"additionalProperties":False}
        with patch.object(controller, "_ollama_endpoint",
                           return_value="http://127.0.0.1:11434/api/chat"), \
             patch.object(controller.urllib.request, "urlopen", side_effect=error):
            with self.assertRaisesRegex(controller.TransientControllerError,
                                         r"HTTP 500.*model runner exited"):
                controller._infer("system", "user", schema, 100)

    def test_anyof_schema_is_supported_for_nullable_fields(self):
        schema = {"type":"object","properties":{"subject":{"anyOf":[
            {"type":"string","minLength":1},{"type":"null"}]}},
            "required":["subject"],"additionalProperties":False}
        controller._validate_schema_shape(schema)
        self.assertTrue(controller._valid_value({"subject": None}, schema))
        self.assertTrue(controller._valid_value({"subject": "hello"}, schema))
        normalized = controller._ollama_schema(schema)
        self.assertEqual(normalized["properties"]["subject"]["type"], ["string", "null"])
        self.assertTrue(controller._valid_value({"subject": None}, normalized))




    def test_plain_text_reuses_warm_loaded_ollama_context_without_reload(self):
        chunks = [
            {"message": {"content": "For Oak Street Bakery, scheduled trash pickup could help your kitchen."}, "done": False},
            {"message": {"content": ""}, "done": True, "done_reason": "stop"},
        ]
        response = io.BytesIO(b"".join(json.dumps(c).encode() + b"\n" for c in chunks))
        with patch.object(controller, "_ollama_endpoint",
                          return_value="http://127.0.0.1:11434/api/chat"), \
             patch.object(controller, "_loaded_model_context", return_value=8192), \
             patch.object(controller.urllib.request, "urlopen", return_value=response) as urlopen:
            result = controller._infer_text("Write one paragraph.", "Use these facts.", 256)
        self.assertIn("Oak Street Bakery", result)
        sent = json.loads(urlopen.call_args.args[0].data)
        self.assertEqual(sent["options"]["num_ctx"], 8192)

    def test_plain_text_stops_stream_at_first_paragraph_break(self):
        chunks = [
            {"message": {"content": "\n\n"}, "done": False},
            {"message": {"content": "For Oak Street Bakery, scheduled business trash pickup could take daily kitchen waste off your plate."}, "done": False},
            {"message": {"content": "\n\nHere is a second unwanted paragraph"}, "done": False},
            {"message": {"content": " that would otherwise waste CPU tokens."}, "done": False},
        ]
        response = io.BytesIO(b"".join(json.dumps(c).encode() + b"\n" for c in chunks))
        with patch.object(controller, "_ollama_endpoint",
                          return_value="http://127.0.0.1:11434/api/chat"), \
             patch.object(controller, "_loaded_model_context", return_value=None), \
             patch.object(controller.urllib.request, "urlopen", return_value=response):
            result = controller._infer_text("Write one paragraph.", "Use these facts.", 256)
        self.assertEqual(
            result,
            "For Oak Street Bakery, scheduled business trash pickup could take daily kitchen waste off your plate.",
        )

    def test_plain_text_salvages_complete_sentence_at_full_length_limit(self):
        long_cut = (
            "For Oak Street Bakery, scheduled business trash pickup could handle your daily kitchen waste. "
            "Additionally we can also help with an unfinished trailing"
        )
        with patch.object(controller, "OUTREACH_FIRST_PASS_TOKENS", 256), \
             patch.object(controller, "_loaded_model_context", return_value=None), \
             patch.object(controller, "_post_ollama_json",
                          return_value={"message": {"content": long_cut}, "done_reason": "length"}):
            result = controller._infer_text("Write one paragraph.", "Use these facts.", 256)
        self.assertEqual(
            result,
            "For Oak Street Bakery, scheduled business trash pickup could handle your daily kitchen waste.",
        )


    def test_plain_text_prefills_qwen3_required_opening_via_raw_generate(self):
        chunks = [
            {"response": " scheduled business trash pickup", "done": False},
            {"response": " could handle your daily kitchen waste smoothly.", "done": False},
            {"response": "", "done": True, "done_reason": "stop", "eval_count": 14},
        ]
        response = io.BytesIO(b"".join(json.dumps(c).encode() + b"\n" for c in chunks))
        with patch.object(controller, "MODEL", "qwen3:4b"),              patch.object(controller, "_ollama_endpoint",
                          return_value="http://127.0.0.1:11434/api/chat"),              patch.object(controller, "_loaded_model_context", return_value=8192),              patch.object(controller.urllib.request, "urlopen", return_value=response) as urlopen:
            result = controller._infer_text(
                "Write one paragraph. Begin 'For Oak Street Bakery,' and speak directly.",
                "Use these facts.",
                256,
            )
        self.assertEqual(
            result,
            "For Oak Street Bakery, scheduled business trash pickup could handle your daily kitchen waste smoothly.",
        )
        req = urlopen.call_args.args[0]
        self.assertEqual(req.full_url, "http://127.0.0.1:11434/api/generate")
        sent = json.loads(req.data)
        self.assertTrue(sent["raw"])
        self.assertTrue(sent["stream"])
        self.assertTrue(
            sent["prompt"].endswith("<|im_start|>assistant\n<think>\n\n</think>\n\nFor Oak Street Bakery,")
        )
        self.assertIn("\n\n", sent["options"]["stop"])

    def test_plain_text_skips_meta_planning_paragraph_and_captures_real_paragraph(self):
        chunks = [
            {"message": {"content": "Okay, the user wants me to write a short benefit paragraph for Oak Street Bakery."}, "done": False},
            {"message": {"content": "\n\nFor Oak Street Bakery, scheduled business trash pickup could handle daily kitchen waste smoothly."}, "done": False},
            {"message": {"content": "\n\nExtra trailing note that should be ignored."}, "done": False},
        ]
        chat_response = io.BytesIO(b"".join(json.dumps(c).encode() + b"\n" for c in chunks))
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req)
            if req.full_url.endswith("/api/generate"):
                raise controller.urllib.error.HTTPError(
                    req.full_url, 404, "Not Found", {}, io.BytesIO(b"not found")
                )
            return chat_response

        with patch.object(controller, "MODEL", "qwen3:4b"),              patch.object(controller, "_ollama_endpoint",
                          return_value="http://127.0.0.1:11434/api/chat"),              patch.object(controller, "_loaded_model_context", return_value=None),              patch.object(controller.urllib.request, "urlopen", side_effect=fake_urlopen):
            result = controller._infer_text(
                "Write one paragraph. Begin 'For Oak Street Bakery,' and speak directly.",
                "Use these facts.",
                256,
            )
        self.assertEqual(
            result,
            "For Oak Street Bakery, scheduled business trash pickup could handle daily kitchen waste smoothly.",
        )
        self.assertEqual([c.full_url for c in calls], [
            "http://127.0.0.1:11434/api/generate",
            "http://127.0.0.1:11434/api/chat",
        ])
        sent = json.loads(calls[1].data)
        self.assertEqual([m["role"] for m in sent["messages"]], ["system", "user"])
    def test_custom_template_prefix_uses_raw_chatml_prefill(self):
        chunks = [
            {"response": " scheduled business trash pickup", "done": False},
            {"response": " could help keep your storefront tidy.", "done": False},
            {"response": "", "done": True, "done_reason": "stop", "eval_count": 12},
        ]
        response = io.BytesIO(b"".join(json.dumps(c).encode() + b"\n" for c in chunks))
        with patch.object(controller, "MODEL", "qwen3:4b"), \
             patch.object(controller, "_ollama_endpoint",
                          return_value="http://127.0.0.1:11434/api/chat"), \
             patch.object(controller, "_loaded_model_context", return_value=8192), \
             patch.object(controller.urllib.request, "urlopen", return_value=response) as urlopen:
            result = controller._infer_text(
                "Write one paragraph. Begin 'At Oak Street Bakery,' and speak directly.",
                "Use these facts.",
                256,
            )

        self.assertEqual(
            result,
            "At Oak Street Bakery, scheduled business trash pickup could help keep your storefront tidy.",
        )
        req = urlopen.call_args.args[0]
        self.assertEqual(req.full_url, "http://127.0.0.1:11434/api/generate")
        sent = json.loads(req.data)
        self.assertTrue(sent["raw"])
        self.assertTrue(sent["prompt"].endswith("At Oak Street Bakery,"))
    def test_strips_stray_closing_think_tags_in_prefill_and_extract(self):
        self.assertEqual(
            controller._extract_clean_paragraph(
                "For Bob Roofing, scheduled trash pickup could help your crew. </think>",
                required_prefix="For Bob Roofing,",
            ),
            "For Bob Roofing, scheduled trash pickup could help your crew.",
        )
        self.assertEqual(
            controller._extract_clean_paragraph(
                "internal planning note</think>\n\nFor Bob Roofing, scheduled trash pickup could help your crew.",
                required_prefix="For Bob Roofing,",
            ),
            "For Bob Roofing, scheduled trash pickup could help your crew.",
        )
        chunks = [
            {"response": "</think>\n\nscheduled business trash pickup could help your storefront.</think>", "done": False},
            {"response": "", "done": True, "done_reason": "stop", "eval_count": 10},
        ]
        response = io.BytesIO(b"".join(json.dumps(c).encode() + b"\n" for c in chunks))
        with patch.object(controller, "MODEL", "qwen3:4b"), \
             patch.object(controller, "_ollama_endpoint",
                          return_value="http://127.0.0.1:11434/api/chat"), \
             patch.object(controller, "_loaded_model_context", return_value=8192), \
             patch.object(controller.urllib.request, "urlopen", return_value=response):
            result = controller._infer_text(
                "Write one paragraph. Begin 'For Oak Street Bakery,' and speak directly.",
                "Use these facts.",
                256,
            )
        self.assertEqual(
            result,
            "For Oak Street Bakery, scheduled business trash pickup could help your storefront.",
        )
        self.assertNotIn("think", result.lower())


class ControllerServerSecurityTests(unittest.TestCase):
    def test_defaults_to_loopback_bind(self):
        import importlib
        import os
        import qwen_controller_server as server

        saved = os.environ.pop("EL_GRANDE_CONTROLLER_BIND", None)
        try:
            importlib.reload(server)
            self.assertEqual(server.BIND, "127.0.0.1")
        finally:
            if saved is not None:
                os.environ["EL_GRANDE_CONTROLLER_BIND"] = saved
            importlib.reload(server)

    def test_authorized_requires_valid_bearer_token_and_local_or_private_peer(self):
        import qwen_controller_server as server

        token = "a" * 40
        handler = server.Handler.__new__(server.Handler)
        handler.client_address = ("127.0.0.1", 54321)

        with patch.object(server, "TOKEN", token):
            handler.headers = {"Authorization": "Bearer " + token}
            self.assertTrue(handler._authorized())

            handler.headers = {"Authorization": "Bearer " + ("b" * 40)}
            self.assertFalse(handler._authorized())

            handler.headers = {}
            self.assertFalse(handler._authorized())

            handler.client_address = ("8.8.8.8", 54321)
            handler.headers = {"Authorization": "Bearer " + token}
            self.assertFalse(handler._authorized())

        with patch.object(server, "TOKEN", "short-token"):
            handler.client_address = ("127.0.0.1", 54321)
            handler.headers = {"Authorization": "Bearer short-token"}
            self.assertFalse(handler._authorized())

if __name__ == "__main__":
    unittest.main()
