"""Exercise the offline handling of Dynamo gauges and Mooncake counters."""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / (
    "examples/single-node-kv/deepseek-v41-flash-1214/best-deploy/diagnostics/layer_metrics.py"
)
SPEC = importlib.util.spec_from_file_location("deepseek_layer_metrics", SOURCE)
METRICS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(METRICS)


class LayerMetricsTests(unittest.TestCase):
    def test_formal_window_gauges_and_operation_deltas(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        queue = "dynamo_backend_admission_request_queue_count"
        tokens = "vllm:prompt_tokens_total"
        latency = "vllm:mooncake_store_operation_time_seconds"
        labels = '{operation="load_get",status="ok"}'
        with tempfile.TemporaryDirectory() as temporary:
            attempt = Path(temporary)
            for index, (offset, depth, count, duration, calls) in enumerate([
                (-30, 42, 1, 0.01, 1),
                (0, 2, 100, 0.10, 10),
                (30, 8, 200, 0.30, 20),
                (60, 0, 10, 0.40, 30),
                (90, 99, 50, 0.51, 40),
            ]):
                snapshot = attempt / f"metrics-{index:04d}"
                snapshot.mkdir()
                (snapshot / "time.json").write_text(json.dumps({
                    "at": (start + timedelta(seconds=offset)).isoformat()
                }))
                (snapshot / "19184-summary.txt").write_text(
                    f"master={{Mem Storage: 1.8 TB / 2.00 TB ({80+index:.1f}%)"
                    f" | Mem Eviction: Success/Attempts={index}/{index}, keys={index*100}, size=20 GB}}"
                )
                (snapshot / "19181.prom").write_text(
                    f"# TYPE {queue} gauge\n{queue} {depth}\n"
                    f"# TYPE {tokens} counter\n{tokens} {count}\n"
                    f"# TYPE {latency} histogram\n"
                    f"{latency}_count{labels} {calls}\n"
                    f"{latency}_sum{labels} {duration}\n"
                )
            manifest = {"instances": {"worker-a": {"system_port": 19181}}}
            result = METRICS.summarize(attempt, manifest, start, start + timedelta(seconds=60))
        worker = result["worker-a"]
        self.assertEqual(worker["samples"], 3)
        self.assertEqual(worker["span_seconds"], 60)
        series = {item["name"]: item for item in worker["series"]}
        self.assertEqual(series[queue]["mean"], 10 / 3)
        self.assertEqual(series[queue]["max"], 8)
        self.assertNotIn("delta", series[queue])
        self.assertIsNone(series[tokens]["delta"])
        self.assertEqual(series[tokens]["reason"], "insufficient_samples_or_reset")
        self.assertAlmostEqual(worker["mooncake_operations"][0]["mean_latency_ms"], 15.0)
        self.assertFalse(result["frontend"]["available"])
        pool = result["mooncake_master"]["pool_summary"]
        self.assertEqual(pool["usage_peak_pct"], 83.0)
        self.assertEqual(pool["eviction_success_delta"], 2)
        self.assertEqual(pool["evicted_keys_delta"], 200)

    def test_router_worker_gauges_keep_identity_and_timestamps(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        metric = "dynamo_frontend_worker_active_decode_blocks"
        with tempfile.TemporaryDirectory() as temporary:
            attempt = Path(temporary)
            for index, (offset, a, b) in enumerate([
                (-30, 99, 99), (0, 3, 21), (30, 8, 12), (60, 99, 99),
            ]):
                snapshot = attempt / f"metrics-{index:04d}"
                snapshot.mkdir()
                stamp = start + timedelta(seconds=offset)
                (snapshot / "time.json").write_text(json.dumps({"at": stamp.isoformat()}))
                (snapshot / "19182.prom").write_text(
                    f'# TYPE {metric} gauge\n'
                    f'{metric}{{worker_id="a"}} {a}\n'
                    f'{metric}{{worker_id="b"}} {b}\n'
                    'dynamo_frontend_router_pending_requests 17\n'
                )
            result = METRICS.router_worker_metrics(attempt, start, start + timedelta(seconds=30))
        self.assertEqual(result["samples"], 2)
        self.assertEqual(result["span_seconds"], 30)
        series = {item["labels"]["worker_id"]: item for item in result["series"]}
        self.assertEqual(set(series), {"a", "b"})
        self.assertEqual(series["a"]["mean"], 5.5)
        self.assertEqual(series["b"]["max"], 21)
        self.assertEqual(series["b"]["observations"], [
            {"at": start.isoformat(), "value": 21},
            {"at": (start + timedelta(seconds=30)).isoformat(), "value": 12},
        ])
