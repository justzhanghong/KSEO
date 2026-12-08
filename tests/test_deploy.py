import json
from pathlib import Path
import unittest

import deploy
import verify_api


ROOT = Path(__file__).resolve().parents[1]


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.config = deploy.read_json(ROOT / "fleet.example.json")
        deploy.validate_config(self.config)

    def test_worker_roles_follow_live_recipe(self):
        for node, role in (("node2", "prefill"), ("node3", "prefill"),
                           ("node4", "decode"), ("node5", "decode")):
            with self.subTest(node=node):
                _, image, command, assets = deploy.command_plan(self.config, node, role, "cpu-check")
                self.assertTrue(image.endswith(self.config["image_digest"]))
                self.assertEqual(deploy.argument(command, "--restart"), "on-failure:5")
                self.assertEqual(deploy.argument(command, "--disaggregation-mode"), role)
                self.assertEqual(deploy.argument(command, "--max-model-len"), "1048576")
                spec = json.loads(deploy.argument(command, "--speculative-config"))
                self.assertEqual((spec["rejection_sample_method"], spec["num_speculative_tokens"]), ("standard", 5))
                config_file, = assets.values()
                cache = json.loads(config_file)
                self.assertEqual(cache["protocol"], "rdma")
                self.assertEqual(cache["global_segment_size"], "190GB")
                self.assertTrue(cache["master_server_address"].endswith(":29511"))
                if role == "decode":
                    self.assertNotIn("--enforce-eager", command)
                    self.assertIn("--use-replayssm", command)
                    self.assertIn("--enable-flashinfer-autotune", command)
                    self.assertEqual(deploy.argument(command, "--max-cudagraph-capture-size"), "768")
                    self.assertEqual(json.loads(deploy.argument(command, "--additional-config"))["decode_backend"],
                                     "latency_specialized")
                else:
                    self.assertEqual(deploy.argument(command, "--long-prefill-token-threshold"), "4096")
                    self.assertIn("--enable-eplb", command)

    def test_frontend_and_admission_share_private_entry(self):
        _, _, frontend, _ = deploy.command_plan(self.config, "node3", "frontend", "cpu-check")
        self.assertEqual(deploy.argument(frontend, "--http-port"), "29680")
        self.assertEqual(deploy.argument(frontend, "--router-mode"), "least-loaded")
        self.assertIn("dst=/opt/rsi-dynamo/dynamo/_core.abi3.so,readonly", " ".join(frontend))
        self.assertIn("NVIDIA_VISIBLE_DEVICES=void", frontend)
        _, image, admission, _ = deploy.command_plan(self.config, "node3", "admission", "cpu-check")
        self.assertEqual(image, self.config["images"]["admission"]["id"])
        self.assertEqual(deploy.argument(admission, "--port"), "29687")
        self.assertEqual(deploy.argument(admission, "--stream-guard-mode"), "abort")
        self.assertEqual(deploy.argument(admission, "--upstream"), "http://127.0.0.1:29680")

    def test_nginx_routes_traffic_and_four_original_metrics_aliases(self):
        config = deploy.render_nginx(self.config)
        self.assertIn("listen 18080;", config)
        self.assertIn("proxy_pass http://10.20.30.13:29687;", config)
        for suffix in range(127, 131):
            self.assertIn(f"location = /metrics/node{suffix}", config)
        self.assertNotIn("/metrics/node126", config)
        self.assertIn("proxy_buffering off;", config)

    def test_placement_and_frozen_ports_are_validated(self):
        with self.assertRaisesRegex(ValueError, "assigned to"):
            deploy.command_plan(self.config, "node4", "prefill", "cpu-check")
        self.config["ports"]["frontend"] = self.config["ports"]["admission"]
        with self.assertRaisesRegex(ValueError, "distinct"):
            deploy.validate_config(self.config)

    def test_verify_fixture_has_valid_minimum_dimensions(self):
        from base64 import b64decode
        raw = b64decode(verify_api.png())
        self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(raw[16:24], b"\x00\x00\x00\x20" * 2)


if __name__ == "__main__":
    unittest.main()
