import importlib.util
import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


def tool(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "runtime" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def nginx(retry=""):
    return ('http {\n'
            '    server {\n'
            '        location = /metrics/node127 {\n'
            '            proxy_pass http://10.20.30.12:29181/metrics;\n'
            '        }\n'
            '        location / {\n'
            + retry
            + '            proxy_pass http://10.20.30.13:29685;\n'
            '        }\n'
            '    }\n'
            '}\n')


class RolloutTests(unittest.TestCase):
    def setUp(self):
        self.render = tool("render-frontend-rollout").render
        self.active = "10.20.30.13:29685"
        self.candidate = "10.20.30.13:29690"

    def test_gray_keeps_metrics_route_and_existing_no_retry_directive(self):
        original = nginx("            proxy_next_upstream off;\n")
        with self.subTest():
            gray = self.render(original, self.active, self.candidate, 10)
            self.assertIn(f"server {self.active} weight=90 max_fails=0;", gray)
            self.assertIn(f"server {self.candidate} weight=10 max_fails=0;", gray)
            self.assertEqual(gray.count("proxy_next_upstream off;"), 1)
            self.assertIn("proxy_pass http://10.20.30.12:29181/metrics;", gray)
        self.assertEqual(self.render(original, self.active, self.candidate, 0), original)
        self.assertEqual(self.render(original, self.active, self.candidate, 100),
                         original.replace(self.active, self.candidate))

    def test_gray_disables_retries_when_not_set(self):
        gray = self.render(nginx(), self.active, self.candidate, 50)
        self.assertEqual(gray.count("weight=50 max_fails=0;"), 2)
        self.assertEqual(gray.count("proxy_next_upstream off;"), 1)

    def test_unsafe_or_ambiguous_baselines_are_rejected(self):
        for original in ("worker_shutdown_timeout 30s;\n" + nginx(), nginx() * 2,
                         nginx("            proxy_next_upstream timeout;\n")):
            with self.subTest(original=original), self.assertRaises(ValueError):
                self.render(original, self.active, self.candidate, 10)

    def test_release_identity_matches_example_deployment(self):
        config = json.loads((ROOT / "fleet.example.json").read_text())
        profile = json.loads((ROOT / "profiles/runtime-identity.json").read_text())["frontend_release"]
        self.assertEqual(config["runtime_sha256"]["frontend_core"], profile["sha256"])
        expected = {file: digest for digest, file in map(str.split,
                    (ROOT / "runtime/kimi-xtml-recovery.sha256").read_text().splitlines())}
        self.assertEqual(profile["parser_source_sha256"], expected["kimi_k3.rs.upstream"])
        self.assertEqual(profile["patched_parser_source_sha256"], expected["kimi_k3.rs.recovery"])


if __name__ == "__main__":
    unittest.main()
