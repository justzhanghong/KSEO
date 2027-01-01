import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kseo import config, demo, workflow_v1 as wf, workflow_v1_client as client
from kseo.cli import audit
from kseo.runner import Runner
from kseo.util import KSEOError, digest, file_digest, read_json, write_json
from kseo.validation import gates, ingest_stage


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.task = self.root / "v1.json"
        from kseo.cli import parser
        wf.prepare(parser().parse_args(["workflow-v1", "--demo", "--out", str(self.task)]))
        self.cfg = config.load(self.task)
        self.spec = self.cfg["validation"]
        self.plan = self.spec["agentx"]
        self.workload = Path(self.cfg["inputs"]["workload"])
        self.rows = [
            dict(request_id=r["request_id"], payload_sha256=r["payload_sha256"], status="completed",
                 start_ms=r["offset_ms"], first_ms=r["offset_ms"] + 23, end_ms=r["offset_ms"] + 500,
                 input_tokens=r["input_tokens"], output_tokens=16, done=True)
            for r in self.plan["requests"]
        ]

    def speed(self, rows, **runtime):
        return self.evaluate("benchmark", "requests", rows, {"window_ms": wf.WINDOW_MS, **runtime})

    def evaluate(self, stage, key, rows, metadata):
        path = self.root / f"{key}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        result = self.root / "result.json"
        payload = dict(schema_version=1, kind="synthetic", identity={"phase": "candidate"},
                       runtime=metadata, **{key + "_file": path.name, key + "_file_sha256": file_digest(path)})
        write_json(result, payload)
        return ingest_stage(result, payload["identity"], "synthetic", stage, self.spec)

    def test_non_profile_measured_validation_is_unchanged(self):
        task = demo.task()
        task["mode"] = "measured"
        task["inputs"].update(model_revision="rev", image="x@sha256:" + "1" * 64,
                              workload_sha256="a" * 64)
        with self.assertRaisesRegex(KSEOError, "final_accuracy"):
            config.validate(task)

    def test_measured_frozen_contract_without_three_suite_gate(self):
        base = demo.task()
        base["mode"] = "measured"
        base["inputs"].update(model_revision="weights", image="img@sha256:" + "0" * 64)
        base["resources"]["gpu_count"] = 4
        base["steps"].insert(1, {"name": "deploy", "command": ["deploy"]})
        base["public_evaluator"] = ["/synthetic/evaluator"]
        write_json(self.workload, dict(fixed_concurrency=7, contract_sha256="1"*64, endpoint_sha256="2"*64,
                                       run_id="S0", baseline_tpgs=1, manifest_sha256="0"*64,
                                       vllm_correct=1255, vllm_raw_sha256="a"*64))
        gen = dict(self.spec["gsm8k"]["generation"], context_limit=131072, thinking="no_think",
                   output_limit="fixed", first_max_output_tokens=32768)
        live = wf.make_task(base, self.workload, None, gen)
        self.assertEqual(config.validate(live)["validation"]["gsm8k"]["samples"], 1319)
        self.assertEqual(live["optimizer"], base["optimizer"])
        for step in live["steps"][-2:]:
            self.assertEqual(step["timeout_seconds"], 43200)
            self.assertEqual(step["command"], base["public_evaluator"])
        for change in (dict(thinking="think"), dict(context_limit=65536),
                       dict(first_max_output_tokens=32767), dict(first_max_output_tokens=32769),
                       dict(output_limit="context_remaining", first_max_output_tokens=None)):
            with self.assertRaises(KSEOError):
                wf.make_task(base, self.workload, None, dict(gen, **change))
        with self.assertRaises(KSEOError):
            wf.make_task(base, self.workload, .80, gen)
        for section, key, value in (("agentx", "fixed_concurrency", 8), ("agentx", "window_ms", 3600000),
                                     ("gsm8k", "timeout_seconds", 1), ("gsm8k", "min_accuracy", .8)):
            altered = copy.deepcopy(live)
            altered["validation"][section][key] = value
            with self.assertRaises(KSEOError):
                config.validate(altered)
        self.assertEqual([s["name"] for s in live["steps"]][-2:], ["benchmark", "quality"])
        for key in ("quality", "benchmark"):
            changed = copy.deepcopy(live)
            changed["steps"] = [s for s in changed["steps"] if s["name"] != key]
            with self.assertRaises(KSEOError):
                config.validate(changed)

    def test_frozen_plan_and_gates(self):
        for key in ("workflow", "final_validation"):
            candidate = copy.deepcopy(self.cfg)
            candidate.pop(key) if key == "workflow" else candidate.update(final_validation=False)
            with self.assertRaises(KSEOError):
                config.validate(candidate)
        for mutate in [
            lambda p: p["gates"].pop(),
            lambda p: p["agentx"].update(gpu_count=1),
            lambda p: p["gsm8k"].update(samples=6),
            lambda p: p["agentx"].update(window_ms=899999),
            lambda p: p["objective"].update(field="benchmark.score"),
            lambda p: p.update(final_accuracy={}),
        ]:
            altered = copy.deepcopy(self.cfg)
            mutate(altered["validation"])
            with self.assertRaises(KSEOError):
                config.validate(altered)
        self.workload.write_text("{}")
        with self.assertRaises(KSEOError):
            config.validate(self.cfg)

    def test_window_counts_per_gpu_and_preserves_denominator(self):
        b = self.speed(self.rows[::-1])
        self.assertEqual(b["tpgs"], (512 + 16) * 3 / 900 / 4)
        self.assertEqual(b["ttft_ms"]["p95"], 23)
        self.assertTrue(b["all_completed_in_window"])
        for status in ("failed", "timeout", "not_sent", "drained"):
            items = copy.deepcopy(self.rows)
            row = items[-1]
            if status == "drained":
                row["end_ms"] = wf.WINDOW_MS + 1
            else:
                row.update(status=status, done=False)
                if status == "not_sent":
                    for k in ("start_ms", "end_ms", "first_ms"):
                        row.pop(k)
            observed = self.speed(items)
            self.assertEqual(observed["requests"], 3)
            self.assertEqual(observed["completed_in_window"], 2)
            self.assertEqual(observed["tpgs"], (512 + 16) * 2 / 3600)
            self.assertFalse(gates({"benchmark": observed}, self.spec, "benchmark")[0]["pass"])

    def test_bad_window_or_changed_schedule_rejected(self):
        for bad in (1000, True, 900001):
            with self.assertRaises(KSEOError):
                self.speed(self.rows, window_ms=bad)
        for group in [self.rows[1:], self.rows[:-1] + self.rows[:1]]:
            with self.assertRaises(KSEOError):
                self.speed(group)
        for i, change in [(1, dict(start_ms=999)), (0, dict(end_ms=1001)), (1, dict(input_tokens=0)),
                          (1, dict(output_tokens=100)), (1, dict(done=False)), (1, dict(payload_sha256="other")),
                          (0, dict(first_ms=-1)), (0, dict(status="timeout", done=False))]:
            items = copy.deepcopy(self.rows)
            items[i].update(change)
            with self.assertRaises(KSEOError):
                self.speed(items)

    def test_policy_rejects_parent_cycles(self):
        m = read_json(self.workload)
        m["requests"][0]["parents"] = ["2"]
        write_json(self.workload, m)
        with self.assertRaises(KSEOError):
            wf.trace(self.workload)

    def test_score_from_raw_answers_and_frozen_ids(self):
        import hashlib
        rows = [dict(sample_id=s, status="completed", prompt_sha256=hashlib.sha256(p.encode()).hexdigest(),
                     generation_sha256=digest(self.spec["gsm8k"]["generation"]), final_content=f"#### {g}")
                for s, p, g in wf.questions()]
        def grade(data):
            return self.evaluate("quality", "samples", data, {})
        rows[0].update(correct=True, final_content="#### -12345678901234")
        rows[1].update(status="failed")
        rows[2].update(final_content="#### 1\n#### 2")
        score = grade(rows)
        self.assertEqual(score["accuracy"], 1316 / 1319)
        self.assertEqual(score["failed_requests"], 1)
        self.assertEqual(score["unparseable"], 1)
        self.assertFalse(all(g["pass"] for g in gates({"quality": score}, self.spec, "quality")))
        for altered in (rows[:-1], rows[1:] + rows[:1], rows[:-1] + rows[:1],
                        [dict(rows[0], prompt_sha256="foreign")] + rows[1:]):
            with self.assertRaises(KSEOError):
                grade(altered)

    def test_strict_numeric_answers(self):
        self.assertEqual(wf.numeric_answer("reason\n#### -1,024.00"), -1024)
        for wrong in ("42", "#### 1,23", "#### 1\n#### 2", "#### 1\nother", "#### NaN"):
            self.assertIsNone(wf.numeric_answer(wrong))

    def test_stream_requires_actual_terminal_and_usage(self):
        def wire(value):
            return b"data: " + json.dumps(value).encode() + b"\n"
        data = [wire(dict(choices=[dict(delta={"content": "ok"}, finish_reason=None)])),
                wire(dict(choices=[dict(delta={}, finish_reason="stop")])),
                wire(dict(choices=[], usage={"prompt_tokens": 5, "completion_tokens": 2})), b"data: [DONE]\n"]
        with patch.object(client, "call", return_value=io.BytesIO(b"".join(data))):
            self.assertEqual(client.stream({}, lambda: 5)["output_tokens"], 2)
        for missing in (0, 1, 2, 3):
            with patch.object(client, "call", return_value=io.BytesIO(b"".join(data[:missing] + data[missing + 1:]))):
                with self.assertRaises(KSEOError):
                    client.stream({}, lambda: 5)

    def test_dependency_failure_excludes_later_attempts(self):
        rows = wf.trace(self.workload)
        with patch.object(client, "stream", side_effect=TimeoutError) as invoke, patch.object(client.time, "sleep"):
            result = client.replay(rows, "test")
        self.assertEqual(invoke.call_count, 1)
        self.assertEqual([x["status"] for x in result], ["timeout", "not_sent", "not_sent"])
        self.assertEqual(self.speed(result)["tpgs"], 0)

    def test_local_http_replay_and_independent_grading(self):
        """只用本机环回服务，缩短等待时钟，检查实测客户端收发。"""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import os
        import threading
        from decimal import Decimal
        hits = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                hits.append(req)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream" if req["stream"] else "application/json")
                self.end_headers()
                if req["stream"]:
                    for record in (dict(choices=[dict(delta={"content": "ok"}, finish_reason=None)]),
                                   dict(choices=[dict(delta={}, finish_reason="stop")]),
                                   dict(choices=[], usage={"prompt_tokens": 512, "completion_tokens": 4})):
                        self.wfile.write(b"data: " + json.dumps(record).encode() + b"\n\n")
                    self.wfile.write(b"data: [DONE]\n\n")
                else:
                    obj = dict(choices=[dict(message=dict(content="#### 7"), finish_reason="stop")],
                               usage={"prompt_tokens": 28, "completion_tokens": 4})
                    self.wfile.write(json.dumps(obj).encode())

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/v1"
                rows = wf.trace(self.workload)
                with patch.dict(os.environ, {"KSEO_BASE_URL": url, "KSEO_API_KEY": "", "NO_PROXY": "127.0.0.1"}):
                    with patch.object(client.time, "sleep"):
                        records = client.replay(rows, "mock")
                    with patch.object(client, "questions", return_value=[("gsm8k-0", "mock question", Decimal(7))]):
                        samples = client.evaluate_math("mock", self.spec["gsm8k"]["generation"])
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(self.speed(records)["output_tokens"], 12)
        self.assertEqual(len(hits), 4)
        self.assertEqual([x["messages"] for x in hits[:3]], [r["payload"]["messages"] for r in rows])
        self.assertEqual(samples[0]["status"], "completed")
        self.assertEqual(samples[0]["final_content"], "#### 7")
        self.assertEqual(hits[-1]["messages"], [dict(role="user", content="mock question")])
        self.assertNotIn("max_tokens", hits[-1])

    def test_gsm_output_budget(self):
        gen = dict(self.spec["gsm8k"]["generation"], context_limit=131072, output_limit="fixed",
                   first_max_output_tokens=32768, thinking="no_think")
        for count, reason, content, expected in (
                (32768, "length", "", "completed"), (32768, "length", "#### 7", "completed"),
                (32768, "stop", "#### 7", "completed"), (32767, "length", "", "failed"),
                (32769, "stop", "#### 7", "failed")):
            reply = dict(choices=[dict(finish_reason=reason, message=dict(content=content))],
                         usage=dict(prompt_tokens=101, completion_tokens=count))
            with patch.object(client, "questions", return_value=[("gsm8k-0", "example", 7)]), \
                    patch.object(client, "call", return_value=io.StringIO(json.dumps(reply))) as request:
                record, = client.evaluate_math("mock", gen)
            self.assertEqual(request.call_count, 1)
            self.assertEqual(request.call_args.args[0]["max_tokens"], 32768)
            self.assertEqual(record["status"], expected)
            if expected == "completed":
                self.assertEqual(record["final_content"], content)

    def test_search_and_raw_revalidation(self):
        run = self.root / "run"
        state = Runner(run).run(self.task)
        self.assertEqual(state["status"], "COMPLETED")
        self.assertEqual([t["phase"] for t in state["trials"]], ["baseline", "candidate", "final"])
        self.assertEqual(state["best"]["id"], state["trials"][1]["id"])
        self.assertEqual(state["best"]["parameters"]["chunk_tokens"], 1024)
        self.assertEqual(state["trials"][0]["parameters"]["chunk_tokens"], 512)
        self.assertNotEqual(state["trials"][0]["parameters"], state["best"]["parameters"])
        final = run / state["trials"][-1]["directory"]
        self.assertTrue(audit(self.task, final)["pass"])
        for t in state["trials"]:
            self.assertEqual(t["results"]["quality"]["samples"], 1319)
            self.assertEqual(t["results"]["benchmark"]["window_seconds"], 900)
        self.assertIn("GSM8K", (run / "report.md").read_text())
        self.assertIn("TPGS", (run / "report.md").read_text())
        meta = read_json(final / "trial.json")
        meta["round_seconds"] = 3601
        meta["budget_elapsed_seconds"] = 3602
        write_json(final / "trial.json", meta)
        self.assertTrue(audit(self.task, final)["pass"])
        meta["budget_elapsed_seconds"] = 43201
        write_json(final / "trial.json", meta)
        self.assertFalse(audit(self.task, final)["pass"])
        (final / "steps/quality/samples.jsonl").write_bytes(b"{}\n")
        with self.assertRaises(KSEOError):
            audit(self.task, final)
