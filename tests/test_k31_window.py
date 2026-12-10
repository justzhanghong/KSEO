"""Offline regression checks for the one-night production window."""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

TOOL = Path(__file__).resolve().parents[1] / "tools/k31_1p1d"
sys.path.insert(0, str(TOOL))
from settings import CONTEXT, ZONE, load_plan, make_context, site_config


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.local = Path(temporary.name)
        cls.site = site_config(TOOL / "site.example.json")
        ctx = make_context(cls.site, "2026-12-10")
        context = cls.local / "context.json"
        context.write_text(json.dumps(ctx))
        env = patch.dict(os.environ, {CONTEXT: str(context)})
        env.start()
        cls.addClassCleanup(env.stop)

    def test_window_and_retired_nodes_from_cli(self):
        output = subprocess.check_output([sys.executable, "-B", str(TOOL / "window.py"), "--site",
            str(TOOL / "site.example.json"), "--date", "2026-12-10", "plan"], text=True)
        plan = json.loads(output)
        self.assertEqual(plan["start"], "2026-12-10T22:00:00+08:00")
        self.assertEqual(plan["cutoff"], "2026-12-11T06:25:00+08:00")
        self.assertEqual(plan["fallback"], "2026-12-11T06:28:00+08:00")
        self.assertEqual(plan["deadline"], "2026-12-11T07:00:00+08:00")
        self.assertEqual(plan["retire"], ["P002", "D004"])
        midnight = datetime(2026, 12, 11, 2, tzinfo=ZONE)
        self.assertEqual(make_context(self.site, now=midnight, current=True)["id"], plan["id"])

    def test_experiment_fixture_has_independent_control_and_loopback(self):
        template = TOOL / "lab-plan.example.json"
        plan = load_plan(template, "local-test-exp", self.local, self.site)
        self.assertEqual(plan["prefill"]["node"], 2)
        self.assertEqual(plan["decode"]["node"], 4)
        self.assertEqual(plan["frontend"]["argv"][plan["frontend"]["argv"].index("--http-host")+1], "127.0.0.1")
        invalid = self.local / "bad-plan.json"
        invalid.write_text(template.read_text().replace(":27511", ":29511"))
        with self.assertRaisesRegex(ValueError, "Mooncake"):
            load_plan(invalid, "local-test-exp", self.local, self.site)

    def test_nginx_graceful_routing_matches_existing_proxy(self):
        from nginx_routes import SOURCE_LINE, render
        origin = "http {\n" + SOURCE_LINE + "}\n"
        self.assertIn("25% keep", render(origin, 12, 13, 25))
        self.assertIn("x-dynamo-worker-instance-id 13;", render(origin, 12, 13))
        with self.assertRaises(RuntimeError):
            render(origin.replace("http {", "http { worker_shutdown_timeout 3s;"), 12, 13)

    def test_live_segment_on_retiring_node_is_refused(self):
        import production_ops
        def segment(address):
            return {"segment_name": address + ":123", "status": "OK", "protocol": "rdma",
                    "allocator_capacity_bytes": 100}
        keep = [segment(self.site["nodes"][str(n)]["address"]) for n in [3,5] for _ in range(8)]
        with patch.object(production_ops, "pool_details", return_value=keep):
            self.assertEqual(production_ops.verify_pool(None)["capacity_bytes"], 1600)
        with patch.object(production_ops, "pool_details", return_value=keep + [segment("192.0.2.2")]):
            with self.assertRaisesRegex(RuntimeError, "非预期"):
                production_ops.verify_pool(None)

    def test_requester_only_restore_is_idempotent(self):
        from restore_node import configure_store_requester
        import restore_node
        import hashlib
        root = self.local / "restore-node"
        root.mkdir()
        source = root / "mounted.json"
        original = {"mode": "embedded", "global_segment_size": "190GB", "protocol": "rdma"}
        data = json.dumps(original).encode()
        (root / "original-mooncake-roce.json").write_bytes(data)
        source.write_bytes(data)
        receipt = {"mooncake_config": str(source), "mooncake_original_sha256": hashlib.sha256(data).hexdigest()}
        mounts = {"Mounts": [{"Destination": "/mooncake-roce.json", "Source": str(source)}]}
        with patch.object(restore_node, "ROOT", root):
            configure_store_requester(mounts, receipt)
            configure_store_requester(mounts, receipt)
        self.assertEqual(json.loads(source.read_text()),
                         {"mode": "standalone-store", "global_segment_size": 0, "protocol": "rdma"})

    def test_isolate_failure_rolls_back_only_after_preflight(self):
        import production_ops
        import window
        base = self.local / "transaction"
        base.mkdir()
        (base / "trace").mkdir()
        with patch.object(production_ops, "assert_window"), patch.object(window, "stage_preflight",
                side_effect=RuntimeError("preflight")), patch.object(window, "restore") as recovery:
            with self.assertRaisesRegex(RuntimeError, "preflight"):
                window.isolate(base, base / "trace", TOOL / "site.example.json")
            recovery.assert_not_called()
            self.assertFalse((base / "active.json").exists())
        with patch.object(production_ops, "assert_window"), patch.object(window, "stage_preflight"), \
             patch.object(window, "arm_controller") as arm, patch.object(production_ops, "isolate",
                side_effect=RuntimeError("cutover")), patch.object(window, "restore") as recovery:
            with self.assertRaisesRegex(RuntimeError, "cutover"):
                window.isolate(base, base / "trace", TOOL / "site.example.json")
            arm.assert_called_once()
            recovery.assert_called_once_with(base, base / "trace")


if __name__ == "__main__":
    unittest.main()
