"""Single-node deployment checks using CPU fixtures; never invoke Docker/GPU."""
import contextlib
import copy
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/single-node-kv"
SPEC = importlib.util.spec_from_file_location("single_node_manage", EXAMPLE / "manage.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)
# check_reuse intentionally imports the frozen sibling controller at runtime.
with patch.dict(sys.modules, {"manage": mod}):
    SPEC = importlib.util.spec_from_file_location("single_node_reuse", EXAMPLE / "check_reuse.py")
    probe = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(probe)
SPEC = importlib.util.spec_from_file_location("single_node_container", EXAMPLE / "container_app.py")
container_app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(container_app)


class SingleNodeKVTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def config(self, backend="dynamo-vllm"):
        config = json.loads((EXAMPLE / f"two-instance-{backend}.json").read_text())
        config["pool"].update(size_gib=1, host_reserve_gib=1)
        model = self.root / "model"
        model.mkdir(exist_ok=True)
        (model / "config.json").write_text(json.dumps({"max_position_embeddings": 32768}))
        (model / "model.safetensors").write_text("CPU fixture only, not model weights")
        (model / "tokenizer.json").write_text("{}")
        manifest = self.root / ("files-" + backend + ".json")
        if not manifest.exists():
            with contextlib.redirect_stdout(io.StringIO()):
                mod.freeze_model(model, manifest)
        config["model"].update(path=str(model), revision="cpu-fixture-revision", manifest=str(manifest))
        return config

    def prepared(self, backend="dynamo-vllm"):
        config = self.config(backend)
        run = mod.prepare(config, self.root)
        return run, mod.load_run(run)

    def with_draft(self, config):
        draft = self.root / "draft-model"
        draft.mkdir(exist_ok=True)
        (draft / "config.json").write_text(json.dumps({"architectures": ["DSparkDraftModel"]}))
        (draft / "model.safetensors").write_text("CPU draft fixture only")
        manifest = self.root / "draft-model-files.json"
        if not manifest.exists():
            with contextlib.redirect_stdout(io.StringIO()):
                mod.freeze_model(draft, manifest)
        config["engine"]["speculative"] = {
            "method": "dspark", "num_speculative_tokens": 5, "draft_sample_method": "probabilistic",
            "draft_model": {"path": str(draft), "manifest": str(manifest),
                            "repo_id": "CPUFixture/DSpark", "revision": "c" * 40}}
        return config

    def container(self, manifest, role, active=True, owner=None):
        return {"Id": "cpu-container-" + role, "RestartCount": 0,
                "Config": {"Labels": {mod.LABEL: owner or manifest["id"],
                    "com.docker.compose.project": manifest["project"], "com.docker.compose.service": role}},
                "HostConfig": {"DeviceRequests": []},
                "State": {"Running": active, "StartedAt": "CPU fixture timestamp",
                          "Health": {"Status": "healthy"}}}

    def fake_command(self, run, argv, check=True):
        text = ""
        if argv[1:3] == ["context", "inspect"]:
            text = json.dumps([{"Endpoints": {"docker": {"Host": "unix:///cpu-fixture.sock"}}}])
        elif argv[1] == "info":
            text = "cpu-daemon-id"
        elif argv[1:3] == ["image", "inspect"]:
            text = json.dumps([{"Id": "sha256:" + "a" * 64, "RepoDigests": ["cpu@sha256:" + "b" * 64]}])
        elif argv[1] == "run":
            text = json.dumps({"packages": {"vllm": "CPU-fixture", "mooncake-transfer-engine": "0.3.14", "ai-dynamo": "CPU-fixture"},
                               "routing": {"mode": argv[argv.index("--router-mode") + 1], "cli_supported": True,
                                           "kv_event_bridge_supported": True}
                                   if "--dynamo" in argv else None,
                               "speculative": {"method": "dspark", "native_supported": True}
                                   if "--speculative-method" in argv else None,
                               "scope": "CPU fixture only"})
        elif argv[0] == "nvidia-smi":
            text = "0, GPU-CPU-FIXTURE-0\n1, GPU-CPU-FIXTURE-1" if "--query-gpu=index,uuid" in argv else ""
        elif argv[1] == "inspect":
            text = "[]"
        return subprocess.CompletedProcess(argv, 0, text, "")

    def preflight(self, run, manifest):
        with patch.object(mod, "command", side_effect=self.fake_command), patch.object(mod, "available_memory", return_value=1024 * mod.GIB):
            mod.preflight(run, manifest)
        return mod.load_run(run)

    def test_all_four_templates_validate_and_default_help_is_offline(self):
        for path in EXAMPLE.glob("*vllm.json"):
            mod.validate(json.loads(path.read_text()))
        with patch.object(mod.subprocess, "run", side_effect=AssertionError("no execution allowed")):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(mod.main([]), 0)
            self.prepared("vllm")
            self.prepared("dynamo-vllm")

    def test_shared_pool_is_once_per_host_and_clients_contribute_zero(self):
        run, manifest = self.prepared()
        compose = json.loads((run / "compose.json").read_text())
        provider = json.loads((run / "pool/provider/provider.json").read_text())
        self.assertEqual(provider["bytes"], mod.GIB)
        for item in manifest["instances"].values():
            mooncake = json.loads((Path(item["directory"]) / "mooncake.json").read_text())
            self.assertEqual(mooncake["mode"], "standalone-store")
            self.assertEqual(mooncake["global_segment_size"], 0)
            self.assertEqual(mooncake["local_buffer_size"], mod.GIB)
        self.assertEqual(set(compose["services"]), {"master", "provider", "etcd", "nats", "frontend", "a", "b"})

    def test_native_frontend_and_worker_ports_are_different_roles(self):
        for backend in ["vllm", "dynamo-vllm"]:
            run, manifest = self.prepared(backend)
            services = json.loads((run / "compose.json").read_text())["services"]
            self.assertFalse(any("gateway" in name.lower() or "haproxy" in json.dumps(spec).lower() for name, spec in services.items()))
            if backend == "dynamo-vllm":
                self.assertEqual(services["frontend"]["command"][0:3], ["python3", "-m", "dynamo.frontend"])
                self.assertEqual(services["frontend"]["ports"], ["19180:19180"])
                self.assertIn("agg_worker.sh", " ".join(services["a"]["command"]))
            else:
                self.assertNotIn("frontend", services)
                self.assertEqual(services["a"]["command"][:2], ["vllm", "serve"])
            self.assertEqual(services["a"]["ports"], ["127.0.0.21:19181:19181"])
            self.assertEqual(services["b"]["ports"], ["127.0.0.22:19181:19181"])

    def test_load_aware_routing_is_explicit_frozen_and_not_shared_pool_aware(self):
        for name in ["kimi-b300-dynamo-vllm.json", "two-instance-dynamo-vllm.json"]:
            config = json.loads((EXAMPLE / name).read_text())
            self.assertEqual(config["routing"], {"mode": "kv"})
        config = self.config()
        for mode in ["kv", "least-loaded", "round-robin"]:
            config["routing"]["mode"] = mode
            run = mod.prepare(config, self.root)
            manifest = mod.load_run(run)
            frontend = json.loads((run / "compose.json").read_text())["services"]["frontend"]
            self.assertEqual(frontend["command"][-2:], ["--router-mode", mode])
            self.assertFalse(manifest["routing"]["shared_pool_aware"])
            self.assertEqual(manifest["routing"]["kv_aware"], mode == "kv")
            self.assertEqual(manifest["routing"]["load_distribution_acceptance"], "not_tested")
            self.assertEqual(manifest["routing"]["configured_workers"], ["a", "b"])
        manifest["routing"]["mode"] = "least-loaded"
        mod.write_json(run / "manifest.json", manifest)
        with self.assertRaisesRegex(ValueError, "路由合同"):
            mod.load_run(run)

    def test_unsupported_or_worker_overridden_routing_is_rejected(self):
        base = self.config()
        for value in [None, {}, {"mode": "unsupported"}, {"mode": "least-loaded", "shared_cache_type": "hicache"}]:
            config = copy.deepcopy(base)
            if value is None:
                config.pop("routing")
            else:
                config["routing"] = value
            with self.assertRaisesRegex(ValueError, "routing"):
                mod.validate(config)
        base["engine"]["extra_args"] = ["--router-mode", "kv"]
        with self.assertRaises(ValueError):
            mod.validate(base)
        config = self.config("vllm")
        config["routing"] = {"mode": "least-loaded"}
        with self.assertRaisesRegex(ValueError, "没有Dynamo路由"):
            mod.validate(config)

    def test_native_routing_help_check_fails_closed_and_does_not_start_workers(self):
        for code, output in [(0, "least-loaded round-robin"), (1, "least-loaded"), (0, "round-robin only")]:
            result = subprocess.CompletedProcess([], code, output, "CPU fixture")
            with patch.object(container_app.subprocess, "run", return_value=result) as calls:
                if code == 0 and "least-loaded" in output:
                    evidence = container_app.routing_capability("least-loaded")
                    self.assertTrue(evidence["cli_supported"])
                    self.assertEqual(evidence["load_distribution_acceptance"], "not_tested")
                else:
                    with self.assertRaisesRegex(RuntimeError, "native Dynamo CLI"):
                        container_app.routing_capability("least-loaded")
                self.assertEqual(calls.call_args.args[0][1:],
                                 ["-m", "dynamo.frontend", "--router-mode", "least-loaded", "--help"])

    def test_kv_routing_publishes_native_events_with_independent_endpoints(self):
        run, manifest = self.prepared()
        services = json.loads((run / "compose.json").read_text())["services"]
        endpoints = set()
        for name in ["a", "b"]:
            argv = services[name]["command"]
            events = json.loads(argv[argv.index("--kv-events-config") + 1])
            self.assertTrue(events["enable_kv_cache_events"])
            self.assertEqual(events["publisher"], "zmq")
            endpoints.add(events["endpoint"])
            self.assertEqual(services[name]["environment"]["DYN_EVENT_PLANE"], "nats")
            self.assertEqual(services[name]["environment"]["PYTHONHASHSEED"], "0")
        self.assertEqual(len(endpoints), 2)
        self.assertEqual(services["frontend"]["environment"]["DYN_EVENT_PLANE"], "nats")
        self.assertEqual(manifest["routing"]["kv_event_ingestion_acceptance"], "not_tested")

    def test_kimi_native_worker_uses_dynamo_frontend_parsers(self):
        config = json.loads((EXAMPLE / "kimi-b300-dynamo-vllm.json").read_text())
        argv = mod.worker_args(config)
        self.assertIn("--enable-multimodal", argv)
        for flag in ["--dyn-tool-call-parser", "--dyn-reasoning-parser"]:
            self.assertEqual(argv[argv.index(flag) + 1], "kimi_k3")
        self.assertNotIn("--tool-call-parser", argv)
        self.assertNotIn("--enable-auto-tool-choice", argv)
        standalone = mod.worker_args(json.loads((EXAMPLE / "kimi-b300-vllm.json").read_text()))
        self.assertIn("--tool-call-parser", standalone)
        self.assertNotIn("--dyn-tool-call-parser", standalone)

    def test_kimi_defaults_use_native_dspark_and_standard_acceptance(self):
        for name in ["kimi-b300-dynamo-vllm.json", "kimi-b300-vllm.json"]:
            config = json.loads((EXAMPLE / name).read_text())
            spec = mod.speculative_config(config)
            self.assertEqual(spec["method"], "dspark")
            self.assertEqual(spec["rejection_sample_method"], "standard")
            self.assertEqual(spec["model"], "/draft-model")
            self.assertEqual(len(spec["revision"]), 40)
            self.assertNotIn("synthetic", json.dumps(spec))

    def test_day0_rejects_copied_text_only_benchmark_flag(self):
        for backend in ["vllm", "dynamo-vllm"]:
            for flag in ["--language-model-only", "--language-model-only=true"]:
                config = self.config(backend)
                config["engine"]["extra_args"].append(flag)
                with self.assertRaisesRegex(ValueError, "上线验收优先"):
                    mod.prepare(config, self.root)
        self.assertFalse((self.root / "single-node-kv").exists())

    def test_single_instance_reference_preserves_sources_and_engine_tuning(self):
        root = EXAMPLE / "reference/inferencex-b300-vllm"
        catalog = json.loads((root / "catalog.json").read_text())
        self.assertEqual([c["concurrency"] for c in catalog["cases"]], [1, 6, 12, 24, 48, 64])
        for case in catalog["cases"]:
            self.assertEqual(case["nodes"], 1)
            self.assertEqual(mod.digest(root / str(case["id"]) / "source.recipe.yaml"), case["source_recipe_sha256"])
            self.assertEqual(mod.digest(root / str(case["id"]) / "recipe.json"), case["recipe_json_sha256"])
        reference = json.loads((root / "448044/recipe.json").read_text())["roles"]["agg"]
        for backend in ["vllm", "dynamo-vllm"]:
            config = json.loads((EXAMPLE / f"kimi-b300-{backend}.json").read_text())
            mod.validate(config)
            argv = mod.worker_args(config)
            for flag in ["tensor-parallel-size", "decode-context-parallel-size", "kv-cache-dtype", "moe-backend", "attention-config", "compilation-config"]:
                self.assertEqual(argv[argv.index("--" + flag) + 1], str(reference["args"][flag]))
            self.assertEqual(config["engine"]["max_num_seqs"], 64)
            self.assertIn("--enable-expert-parallel", argv)
            self.assertNotIn("--language-model-only", argv)
            self.assertNotIn("--enforce-eager", argv)
            self.assertEqual(mod.speculative_config(config)["num_speculative_tokens"], 4)
            self.assertEqual(config["engine"]["environment"]["VLLM_USE_V2_MODEL_RUNNER"], "1")

    def test_eager_and_performance_env_are_frozen_in_actual_worker_launch(self):
        for backend in ["vllm", "dynamo-vllm"]:
            config = self.config(backend)
            eager = mod.load_run(mod.prepare(config, self.root))
            config["engine"].update(enforce_eager=False, environment={"VLLM_USE_V2_MODEL_RUNNER": "1"})
            run = mod.prepare(config, self.root)
            manifest = mod.load_run(run)
            self.assertNotEqual(eager["cache_prefix"], manifest["cache_prefix"])
            worker = json.loads((run / "compose.json").read_text())["services"]["a"]
            self.assertNotIn("--enforce-eager", worker["command"])
            self.assertEqual(worker["environment"]["VLLM_USE_V2_MODEL_RUNNER"], "1")
            self.assertNotIn('"$MODEL" --enforce-eager', (run / "assets/vendor/dynamo/examples/backends/vllm/launch/agg_worker.sh").read_text())
        config["engine"]["enforce_eager"] = True
        self.assertIn("--enforce-eager", mod.worker_args(config))

    def test_performance_env_cannot_override_ownership_or_routing(self):
        config = self.config()
        for env in [{"PYTHONHASHSEED": "42"}, {"NVIDIA_VISIBLE_DEVICES": "all"}, {"DYN_NAMESPACE": "other"}, {"VLLM_USE_V2_MODEL_RUNNER": True}]:
            config["engine"]["environment"] = env
            with self.assertRaises(ValueError):
                mod.validate(config)
        del config["engine"]["environment"]
        config["engine"]["extra_args"] += ["--enforce-eager"]
        with self.assertRaises(ValueError):
            mod.validate(config)

    def test_draft_weights_are_readonly_and_freeze_into_identity(self):
        for backend in ["vllm", "dynamo-vllm"]:
            config = self.with_draft(self.config(backend))
            run = mod.prepare(config, self.root)
            manifest = mod.load_run(run)
            self.assertTrue(manifest["speculative"]["enabled"])
            services = json.loads((run / "compose.json").read_text())["services"]
            for name in ["a", "b"]:
                self.assertIn(str(self.root / "draft-model") + ":/draft-model:ro", services[name]["volumes"])
                argv = services[name]["command"]
                native = json.loads(argv[argv.index("--speculative-config") + 1])
                self.assertEqual(native["rejection_sample_method"], "standard")
            manifest = self.preflight(run, manifest)
            self.assertEqual(manifest["preflight"]["draft_model"]["revision"], "c" * 40)
            self.assertEqual(manifest["speculative"]["runtime_acceptance"], "not_tested")

    def test_speculative_parameters_and_draft_manifest_change_cache_identity(self):
        config = self.with_draft(self.config())
        first = mod.load_run(mod.prepare(config, self.root))
        config["engine"]["speculative"]["num_speculative_tokens"] = 6
        second = mod.load_run(mod.prepare(config, self.root))
        self.assertNotEqual(first["cache_prefix"], second["cache_prefix"])
        config["engine"]["speculative"]["num_speculative_tokens"] = 5
        (self.root / "draft-model/model.safetensors").write_text("different CPU draft weights")
        other = self.root / "draft-other-manifest.json"
        with contextlib.redirect_stdout(io.StringIO()):
            mod.freeze_model(self.root / "draft-model", other)
        config["engine"]["speculative"]["draft_model"]["manifest"] = str(other)
        third = mod.load_run(mod.prepare(config, self.root))
        self.assertNotEqual(first["cache_prefix"], third["cache_prefix"])

    def test_changed_draft_blocks_preflight_and_running_instance_start(self):
        config = self.with_draft(self.config())
        run = mod.prepare(config, self.root)
        manifest = self.preflight(run, mod.load_run(run))
        (self.root / "draft-model/model.safetensors").write_text("changed CPU fixture")
        infra = [self.container(manifest, role) for role in ["master", "provider", "frontend", "etcd", "nats"]]
        with patch.object(mod, "local_docker", return_value="cpu-daemon-id"), patch.object(mod, "containers", return_value=infra), patch.object(mod, "command", side_effect=self.fake_command), patch.object(mod, "compose_command") as compose:
            with self.assertRaisesRegex(ValueError, "校验失败"):
                mod.action(run, "start-instance", "a")
            compose.assert_not_called()

    def test_synthetic_or_unfrozen_speculation_is_rejected(self):
        base = self.with_draft(self.config())
        for field, value in [("method", "unknown"), ("num_speculative_tokens", True),
                             ("synthetic_acceptance_length", 4.16), ("rejection_sample_method", "synthetic")]:
            config = copy.deepcopy(base)
            config["engine"]["speculative"][field] = value
            with self.assertRaises(ValueError):
                mod.validate(config)
        base["engine"]["speculative"]["draft_model"]["revision"] = "SET_REVISION"
        with self.assertRaises(ValueError):
            mod.validate(base)

    def test_native_dspark_source_capability_is_required(self):
        root = self.root / "cpu-vllm"
        (root / "config").mkdir(parents=True)
        (root / "config/speculative.py").write_text("dspark num_speculative_tokens rejection_sample_method standard")
        implementation = root / "dspark.py"
        implementation.write_text("CPU source marker only")
        support = container_app.speculative_capability(root, "dspark")
        self.assertTrue(support["native_supported"])
        self.assertEqual(support["runtime_acceptance"], "not_tested")
        implementation.unlink()
        with self.assertRaisesRegex(RuntimeError, "native DSpark"):
            container_app.speculative_capability(root, "dspark")
        config = self.with_draft(self.config())
        run = mod.prepare(config, self.root)
        def missing(run, argv, check=True):
            result = self.fake_command(run, argv, check)
            if argv[1] == "run":
                value = json.loads(result.stdout)
                value["speculative"] = None
                result.stdout = json.dumps(value)
            return result
        with patch.object(mod, "command", side_effect=missing), patch.object(mod, "available_memory", return_value=1024 * mod.GIB):
            with self.assertRaisesRegex(ValueError, "禁止静默关闭"):
                mod.preflight(run, mod.load_run(run))

    def test_kv_cli_capability_requires_worker_event_flag_and_native_bridge(self):
        package = self.root / "dynamo-vllm"
        package.mkdir()
        origin = package / "__init__.py"
        origin.write_text("")
        from types import SimpleNamespace
        spec = SimpleNamespace(origin=str(origin))
        source = package / "main.py"
        source.write_text("setup_kv_event_publisher KvEventPublisher enable_kv_cache_events")
        def help_command(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 0, "kv least-loaded" if argv[2] == "dynamo.frontend"
                                               else "--kv-events-config", "")
        with patch.object(container_app.subprocess, "run", side_effect=help_command), patch.object(container_app.importlib.util, "find_spec", return_value=spec):
            evidence = container_app.routing_capability("kv")
            self.assertTrue(evidence["kv_event_bridge_supported"])
            source.write_text("native bridge absent")
            with self.assertRaisesRegex(RuntimeError, "bridge unavailable"):
                container_app.routing_capability("kv")
        with patch.object(container_app.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "kv", "")):
            with self.assertRaisesRegex(RuntimeError, "lacks --kv-events-config"):
                container_app.routing_capability("kv")

    def test_preflight_requires_matching_native_router_capability(self):
        for routing in [None, {"mode": "round-robin", "cli_supported": True},
                        {"mode": "least-loaded", "cli_supported": False}]:
            run, manifest = self.prepared()
            def fake(run, argv, check=True):
                result = self.fake_command(run, argv, check)
                if argv[1] == "run":
                    value = json.loads(result.stdout)
                    if routing is None:
                        value.pop("routing")
                    else:
                        value["routing"] = routing
                    result.stdout = json.dumps(value)
                return result
            with patch.object(mod, "command", side_effect=fake), patch.object(mod, "available_memory", return_value=1024 * mod.GIB):
                with self.assertRaisesRegex(ValueError, "禁止静默回退"):
                    mod.preflight(run, manifest)
            self.assertNotIn("preflight", mod.load_run(run))

    def test_instance_identity_is_shared_but_logs_and_lookup_sockets_are_isolated(self):
        run, manifest = self.prepared()
        services = json.loads((run / "compose.json").read_text())["services"]
        self.assertNotEqual(manifest["instances"]["a"]["directory"], manifest["instances"]["b"]["directory"])
        configs = [json.loads(s["command"][s["command"].index("--kv-transfer-config") + 1]) for s in [services["a"], services["b"]]]
        self.assertEqual(configs[0]["kv_connector_extra_config"]["cache_prefix"], configs[1]["kv_connector_extra_config"]["cache_prefix"])
        self.assertNotEqual(configs[0]["kv_connector_extra_config"]["lookup_rpc_port"], configs[1]["kv_connector_extra_config"]["lookup_rpc_port"])
        for spec in services.values():
            self.assertEqual(spec["logging"]["driver"], "none")
            self.assertNotIn("pid", spec)
        for name in ["master", "provider", "frontend", "a", "b"]:
            self.assertEqual(services[name]["user"], f"{os.getuid()}:{os.getgid()}")
        self.assertIn("cd /run\nexec", (EXAMPLE / "entrypoint.sh").read_text())

    def test_official_sources_unchanged_and_worker_derivative_keeps_full_context(self):
        run, manifest = self.prepared()
        source = json.loads((EXAMPLE / "sources.json").read_text())
        for ref in source["references"]:
            self.assertEqual(mod.digest(EXAMPLE / ref["path"]), ref["sha256"])
        script = run / "assets/vendor/dynamo/examples/backends/vllm/launch/agg_worker.sh"
        python = self.root / "python"
        captured = self.root / "captured.json"
        python.write_text("#!/usr/bin/env python3\nimport json,os,sys\nopen(os.environ['KSEO_CPU_CAPTURE'],'w').write(json.dumps(sys.argv[1:]))\n")
        python.chmod(0o755)
        env = {**os.environ, "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
               "KSEO_CPU_CAPTURE": str(captured), "MAX_MODEL_LEN": "1048576", "MAX_CONCURRENT_SEQS": "128",
               "_PROFILE_OVERRIDE_VLLM_KV_CACHE_BYTES": "1119388000"}
        result = subprocess.run(["bash", str(script), "--model", "/model", "--tensor-parallel-size", "8"],
                                env=env, capture_output=True, text=True, start_new_session=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = json.loads(captured.read_text())
        self.assertEqual(argv[:2], ["-m", "dynamo.vllm"])
        self.assertEqual(argv[argv.index("--max-model-len") + 1], "1048576")
        self.assertNotIn("--kv-cache-memory-bytes", argv)
        self.assertNotIn("dynamo.frontend", argv)

    def test_model_manifest_is_complete_and_rejects_changes_or_overwrite(self):
        config = self.config()
        mod.check_model(config)
        with self.assertRaises(ValueError):
            mod.freeze_model(Path(config["model"]["path"]), Path(config["model"]["manifest"]))
        (Path(config["model"]["path"]) / "model.safetensors").write_text("changed")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            mod.check_model(config)

    def test_concurrent_gpu_overlap_reserved_names_and_context_override_rejected(self):
        base = self.config()
        for change in ["gpu", "name", "context", "synthetic"]:
            config = copy.deepcopy(base)
            if change == "gpu":
                config["instances"][1]["gpus"] = [0]
            elif change == "name":
                config["instances"][0]["name"] = "provider"
            elif change == "context":
                config["engine"]["extra_args"] = ["--max-model-len", "4096"]
            else:
                config["engine"]["extra_args"] = ["--speculative-config", '{"rejection_sample_method":"synthetic"}']
            with self.assertRaises(ValueError):
                mod.validate(config)

    def test_modified_compose_or_frozen_source_rejected(self):
        run, manifest = self.prepared()
        (run / "compose.json").write_text("{}")
        with self.assertRaises(ValueError):
            mod.load_run(run)
        run, manifest = self.prepared()
        (run / "assets/container_app.py").write_text("# modified\n")
        with self.assertRaises(ValueError):
            mod.load_run(run)

    def test_preflight_pins_image_ids_and_does_not_start_a_model(self):
        run, manifest = self.prepared()
        with patch.object(mod, "command", side_effect=self.fake_command) as calls, patch.object(mod, "available_memory", return_value=1024 * mod.GIB):
            mod.preflight(run, manifest)
        self.assertEqual(manifest["preflight"]["scope"], "identity_and_CPU_capability_only")
        services = json.loads((run / "compose.json").read_text())["services"]
        self.assertTrue(all(s["image"].startswith("sha256:") for s in services.values()))
        self.assertFalse(any("--gpus" in call.args[1] or "up" in call.args[1] for call in calls.call_args_list))
        self.assertEqual(manifest["production_acceptance"], "not_tested")

    def test_remote_docker_context_and_low_ram_are_blocked(self):
        run, manifest = self.prepared()
        with patch.dict(os.environ, {"DOCKER_HOST": "ssh://cpu-fixture-host"}):
            with self.assertRaisesRegex(ValueError, "Unix"):
                mod.local_docker(run)
        with patch.object(mod, "command", side_effect=self.fake_command), patch.object(mod, "available_memory", return_value=1):
            with self.assertRaisesRegex(ValueError, "CPU内存不足"):
                mod.preflight(run, manifest)

    def test_start_requires_preflight_and_stop_pool_refuses_active_worker(self):
        run, manifest = self.prepared()
        with patch.object(mod, "local_docker", return_value="cpu-daemon-id"):
            with self.assertRaisesRegex(ValueError, "先执行preflight"):
                mod.action(run, "start-pool")
        with patch.object(mod, "local_docker", return_value="cpu-daemon-id"), patch.object(mod, "containers", return_value=[self.container(manifest, "a")]), patch.object(mod, "compose_command") as compose:
            with self.assertRaisesRegex(ValueError, "仍有实例"):
                mod.action(run, "stop-pool")
            compose.assert_not_called()

    def test_start_sequential_worker_requires_old_one_stopped(self):
        run, manifest = self.prepared()
        manifest["config"]["execution_strategy"] = "sequential"
        manifest["routing"] = mod.routing_contract(manifest["config"])
        manifest["preflight"] = {"passed": True, "docker_daemon_id": "cpu-daemon-id"}
        mod.write_json(run / "manifest.json", manifest)
        current = [self.container(manifest, role) for role in ["master", "provider", "etcd", "nats", "frontend", "a"]]
        with patch.object(mod, "local_docker", return_value="cpu-daemon-id"), patch.object(mod, "containers", return_value=current), patch.object(mod, "compose_command") as compose:
            with self.assertRaisesRegex(ValueError, "串行策略"):
                mod.action(run, "start-instance", "b")
            compose.assert_not_called()

    def test_stop_instance_preserves_pool_and_unowned_container_is_rejected(self):
        run, manifest = self.prepared()
        current = [self.container(manifest, "master"), self.container(manifest, "provider")]
        with patch.object(mod, "local_docker", return_value="cpu-daemon-id"), patch.object(mod, "containers", return_value=current), patch.object(mod, "compose_command") as compose:
            mod.action(run, "stop-instance", "a")
        calls = [call.args[2] for call in compose.call_args_list]
        self.assertEqual(calls, [["stop", "--timeout", "120", "a"], ["rm", "--force", "a"]])
        def bad(run, argv, check=True):
            text = "cpu-container-a" if argv[1] == "ps" else json.dumps([self.container(manifest, "a", owner="other-owner")])
            return subprocess.CompletedProcess(argv, 0, text, "")
        with patch.object(mod, "command", side_effect=bad):
            with self.assertRaisesRegex(ValueError, "归属不符"):
                mod.containers(run, manifest)

    def test_probe_needs_remote_get_cached_usage_correct_output_and_same_pool(self):
        def result(count):
            return {"text": "KSEO_KV_OK", "done_received": True, "finish_reason": "stop",
                    "usage": {"prompt_tokens_details": {"cached_tokens": count}}}
        warm, negative, positive = [result(0)] * 3, [result(0)] * 3, [result(128)] * 3
        self.assertEqual(probe.verdict(warm, negative, positive, 0, 1024, True, "KSEO_KV_OK")["status"], "cross_instance_reuse_observed")
        for before, after, pool in [(None, 1024, True), (0, 0, True), (0, 1024, False)]:
            self.assertEqual(probe.verdict(warm, negative, positive, before, after, pool, "KSEO_KV_OK")["status"], "not_confirmed")
        positive = [result(0)] * 3
        self.assertEqual(probe.verdict(warm, negative, positive, 0, 1024, True, "KSEO_KV_OK")["status"], "not_confirmed")

    def test_probe_missing_metric_is_unknown_and_other_operations_are_excluded(self):
        self.assertIsNone(probe.operation_bytes("# no connector telemetry", "load_get"))
        text = ('# TYPE vllm:mooncake_store_operation_bytes_total counter\n'
                'vllm:mooncake_store_operation_bytes_total{operation="save_put",status="ok"} 4096\n'
                'vllm:mooncake_store_operation_bytes_total{operation="load_get",status="error"} 512\n')
        self.assertEqual(probe.operation_bytes(text, "load_get"), 0)
        text += 'vllm:mooncake_store_operation_bytes_total{operation="load_get",status="ok"} 2048\n'
        self.assertEqual(probe.operation_bytes(text, "load_get"), 2048)
        self.assertIsNone(probe.cached({"usage": {}}))

    def test_worker_restart_creates_new_directory_and_pins_same_image(self):
        run, manifest = self.prepared()
        manifest = self.preflight(run, manifest)
        original = Path(manifest["instances"]["b"]["directory"])
        (original / "logs/keep.log").write_text("previous CPU fixture must remain")
        infra = [self.container(manifest, role) for role in ["master", "provider", "frontend", "etcd", "nats"]]
        with patch.object(mod, "local_docker", return_value="cpu-daemon-id"), patch.object(mod, "containers", return_value=infra), patch.object(mod, "command", side_effect=self.fake_command), patch.object(mod, "compose_command"):
            mod.action(run, "start-instance", "b")
        changed = mod.load_run(run)
        self.assertNotEqual(changed["instances"]["b"]["directory"], str(original))
        self.assertEqual((original / "logs/keep.log").read_text(), "previous CPU fixture must remain")
        service = json.loads((run / "compose.json").read_text())["services"]["b"]
        self.assertTrue(service["image"].startswith("sha256:"))
        self.assertEqual(changed["production_acceptance"], "not_tested")

    def test_changed_daemon_cannot_stop_old_deployment(self):
        run, manifest = self.prepared()
        manifest["preflight"] = {"passed": True, "docker_daemon_id": "original-cpu-daemon"}
        mod.write_json(run / "manifest.json", manifest)
        with patch.object(mod, "local_docker", return_value="different-cpu-daemon"), patch.object(mod, "compose_command") as compose:
            with self.assertRaisesRegex(ValueError, "daemon身份已改变"):
                mod.action(run, "stop-instance", "a")
            compose.assert_not_called()

    def test_sse_reader_preserves_raw_and_actual_cached_usage(self):
        body = (b'data: {"choices":[{"text":"KSEO_","finish_reason":null}]}\n\n'
                b'data: {"choices":[{"text":"KV_OK","finish_reason":"stop"}]}\n\n'
                b'data: {"choices":[],"usage":{"prompt_tokens_details":{"cached_tokens":128}}}\n\n'
                b'data: [DONE]\n\n')
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *_):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        try:
            folder = self.root / "sse-cpu-fixture"
            result = probe.send(f"http://127.0.0.1:{server.server_port}", {"prompt": "CPU fixture"}, folder)
            self.assertEqual((folder / "response.sse").read_bytes(), body)
            self.assertEqual(result["text"], "KSEO_KV_OK")
            self.assertEqual(probe.cached(result), 128)
            self.assertTrue(result["done_received"])
            self.assertIsNotNone(result["ttft_seconds"])
            self.assertIn("not per-token ITL", result["timing_scope"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
