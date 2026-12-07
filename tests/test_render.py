"""Exercise the public offline deployment entrypoint without Docker or GPU."""

import json
from pathlib import Path
import tempfile
import unittest

import deploy


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.config = deploy.config_at(deploy.ROOT / "fleet.example.json")

    def test_five_distinct_local_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            for node in deploy.NODES:
                run = Path(directory) / node
                services = deploy.render(self.config, node, run)["services"]
                self.assertEqual(set(services), set(deploy.REPLICA + (deploy.CONTROL if node == "001" else ())))
                worker = services["worker"]
                argv = worker["command"]
                self.assertEqual(argv[argv.index("--gpu-memory-utilization") + 1], "0.95" if node == "005" else "0.97")
                self.assertEqual(worker["restart"], "on-failure:5")
                self.assertEqual(worker["environment"]["MC_RDMA_BIND_ADDRESS"], self.config["nodes"][node]["gid"])
                store = deploy.json_read(run / "worker/mooncake.json")
                provider = deploy.json_read(run / "provider/provider.json")
                self.assertEqual((store["mode"], store["protocol"], provider["bytes"]),
                                 ("standalone-store", "rdma", 2**41))
                self.assertEqual(store["master_server_address"], "192.0.2.11:50051")
                self.assertFalse(deploy.TOKEN.search((run / "compose.json").read_text()))

    def test_coding_placement(self):
        self.config["coding_core"] = "/tmp/external-core.abi3.so"
        with tempfile.TemporaryDirectory() as directory:
            for node in deploy.NODES:
                run = Path(directory) / node
                services = deploy.render(self.config, node, run)["services"]
                self.assertEqual("messages" in services, node == "001")
                self.assertEqual("admission" in services, node in {"001", "005"})
                self.assertEqual((run / "nginx/nginx.conf").exists(), node in {"001", "005"})

    def test_render_requires_new_directory_for_changed_parameters(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            deploy.render(self.config, "002", run)
            deploy.render(self.config, "002", run)
            self.config["nodes"]["002"]["gpu_memory_utilization"] = "0.90"
            with self.assertRaises(ValueError):
                deploy.render(self.config, "002", run)

    def test_image_inventory_matches_templates(self):
        images = deploy.json_read(deploy.ROOT / "images.json")
        ids = {item["image_id"] for item in images.values()}
        for name in ("profiles/compose.json", "coding/compose.json"):
            profile = json.loads((deploy.ROOT / name).read_text())
            self.assertLessEqual({item["image"] for item in profile.get("services", profile).values()}, ids)


if __name__ == "__main__":
    unittest.main()
