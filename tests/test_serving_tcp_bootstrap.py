"""CPU stub checks only; no vLLM, model or GPU dependency."""
import contextlib
import importlib.util
import io
from pathlib import Path
from types import ModuleType,SimpleNamespace
import sys
import unittest
from unittest.mock import patch


class Tests(unittest.TestCase):
    def fixture(self):
        module=ModuleType('vllm.v1.executor.multiproc_executor')
        original=lambda:'file://synthetic'
        module.get_file_store_init_method=original
        class FakeExecutor:
            def _init_executor(instance):
                value=module.get_file_store_init_method()
                if instance.fail:raise RuntimeError('synthetic parent failure')
                return value
        module.MultiprocExecutor=FakeExecutor
        network=ModuleType('vllm.utils.network_utils')
        network.get_distributed_init_method=lambda host,port:'tcp://'+host+':'+str(port)
        network.get_loopback_ip=lambda:'127.0.0.1'
        network.get_open_port=lambda:12345
        packages={name:ModuleType(name) for name in ['vllm','vllm.v1','vllm.v1.executor','vllm.utils']}
        packages['vllm.v1.executor'].multiproc_executor=module
        packages.update({'vllm.v1.executor.multiproc_executor':module,'vllm.utils.network_utils':network})
        source=Path(__file__).resolve().parents[1]/'examples/adapters/serving_tcp_bootstrap.py'
        spec=importlib.util.spec_from_file_location('synthetic_tcp_bootstrap',source)
        adapter=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,packages):spec.loader.exec_module(adapter)
        instance=object.__new__(adapter.TcpBootstrapExecutor)
        instance.parallel_config=SimpleNamespace(nnodes=1);instance.fail=False
        return instance,module,original

    def test_tcp_uri_and_hook_restoration_after_success_and_failure(self):
        instance,module,original=self.fixture()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(instance._init_executor(),'tcp://127.0.0.1:12345')
            self.assertIs(module.get_file_store_init_method,original)
            instance.fail=True
            with self.assertRaises(RuntimeError):instance._init_executor()
            self.assertIs(module.get_file_store_init_method,original)

    def test_multi_node_rejected_before_native_state_changes(self):
        instance,module,original=self.fixture();instance.parallel_config.nnodes=2
        with self.assertRaises(ValueError):instance._init_executor()
        self.assertIs(module.get_file_store_init_method,original)


if __name__=='__main__':unittest.main()
