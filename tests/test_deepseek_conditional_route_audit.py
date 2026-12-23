"""Unit tests for matching existing Conditional PD events to replay records."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / (
    "examples/single-node-kv/deepseek-v41-flash-1214/best-deploy/diagnostics/conditional_route_audit.py"
)
SPEC = importlib.util.spec_from_file_location("deepseek_conditional_route_audit", SOURCE)
AUDIT = importlib.util.module_from_spec(SPEC)
sys.path.insert(0, str(SOURCE.parent))
try:
    SPEC.loader.exec_module(AUDIT)
finally:
    sys.path.pop(0)


def request(identity, first, latency, tokens, output, cached, phase="profiling"):
    return {"metadata": {"benchmark_phase": phase, "x_request_id": identity}, "metrics": {
        "time_to_first_token": {"unit": "ms", "value": first},
        "request_latency": {"unit": "ms", "value": latency},
        "input_sequence_length": {"unit": "tokens", "value": tokens},
        "output_sequence_length": {"unit": "tokens", "value": output},
        "usage_prompt_cache_read_tokens": {"unit": "tokens", "value": cached},
    }}


class ConditionalRouteAuditTests(unittest.TestCase):
    def test_formal_records_and_path_groups_reconcile(self):
        with tempfile.TemporaryDirectory() as directory:
            attempt = Path(directory)
            path = attempt / "aiperf_artifacts/profile_export.jsonl"
            path.parent.mkdir()
            path.write_text("\n".join(json.dumps(row) for row in [
                request("a", 1000, 1200, 100_000, 11, 95_000),
                request("b", 5000, 5300, 100_000, 11, 96_000),
                request("warmup", 200, 230, 100_000, 2, 95_000, phase="warmup"),
            ]) + "\n")
            events = attempt / "conditional-decode-routes.jsonl"
            events.write_text("\n".join(json.dumps(row) for row in [
                {"request_id": "a", "worker_id": "7", "net_new_tokens": "5000", "overlap_tokens": "95000"},
                {"request_id": "warmup", "worker_id": "7", "net_new_tokens": "1000", "overlap_tokens": "99000"},
            ]) + "\n")
            records = AUDIT.formal_records(path)
            result = AUDIT.reconcile(records, events, 4096)
            result.update(events_sha256=AUDIT.sha256(events), capture={"unparsed": 0})
            (attempt / "conditional-route-audit.json").write_text(json.dumps(result))
            (attempt / "summary.json").write_text(json.dumps({
                "records_sha256": AUDIT.sha256(path), "counts": {"formal_success": 2},
                "tokens": {"input": 200_000, "output": 22, "cache_read": 191_000},
                "ttft_ms": {"mean": 3000}, "tpot_ms": {"mean": 25},
            }))
            self.assertTrue(AUDIT.verify_saved(attempt)["passed"])
            self.assertEqual(result["local_fraction"], .5)
            self.assertEqual(result["local"]["ttft_ms"]["mean"], 1000)
            self.assertEqual(result["without_local_route_event"]["tpot_ms"]["mean"], 30)
            self.assertEqual(result["local_at_or_above_absolute_isl_threshold"], 1)
            self.assertEqual(result["local_by_worker"], {"7": 1})
            strata = AUDIT.stratify(records, events)
            self.assertEqual(set(strata["cohorts"]["local"]), {"4/0/2"})
            self.assertEqual(set(strata["cohorts"]["without_local_route_event"]), {"4/0/2"})
            estimated = AUDIT.estimated_isl_strata(records, events, 4096)
            self.assertEqual(estimated["local_count"], 1)
            self.assertEqual(estimated["cohorts"][0]["lower_inclusive"], 4096)
            self.assertTrue(estimated["cohorts"][0]["absolute_isl_condition_excluded"])
            self.assertEqual(estimated["cohorts"][0]["actual_uncached_tokens"], 5000)
            events.write_text(events.read_text().replace('"5000"', '"5001"'))
            self.assertFalse(AUDIT.verify_saved(attempt)["passed"])

    def test_duplicate_local_route_is_ambiguous(self):
        records = {"a": request("a", 1000, 1200, 100_000, 11, 95_000)}
        with tempfile.TemporaryDirectory() as directory:
            events = Path(directory) / "events.jsonl"
            line = json.dumps({"request_id": "a", "worker_id": "7", "net_new_tokens": "5000", "overlap_tokens": "95000"})
            events.write_text(line + "\n" + line + "\n")
            result = AUDIT.reconcile(records, events, 4096)
            self.assertEqual(result["ambiguous_local_requests"], 1)
            self.assertEqual(result["local"]["requests"], 0)
            self.assertEqual(result["without_local_route_event"]["requests"], 0)
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                AUDIT.stratify(records, events)
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                AUDIT.estimated_isl_strata(records, events, 4096)

    def test_estimated_isl_bounds_preserve_actual_uncached_tokens(self):
        records = {key: request(key, 1000, 1200, 100_000, 11, 95_000)
                   for key in ("a", "b", "c", "remote")}
        with tempfile.TemporaryDirectory() as directory:
            events = Path(directory) / "events.jsonl"
            events.write_text("\n".join(json.dumps({"request_id": key, "worker_id": "7",
                                                     "net_new_tokens": str(estimate), "overlap_tokens": "1"})
                                        for key, estimate in (("a", 2047), ("b", 2048), ("c", 4096))))
            result = AUDIT.estimated_isl_strata(records, events, 4096)
            self.assertEqual(result["local_count"], 3)
            self.assertEqual([cohort["lower_inclusive"] for cohort in result["cohorts"]], [0, 2048, 4096])
            self.assertEqual([cohort["upper_exclusive"] for cohort in result["cohorts"]], [2048, 4096, None])
            self.assertEqual([cohort["actual_uncached_tokens"] for cohort in result["cohorts"]], [5000, 5000, 5000])
