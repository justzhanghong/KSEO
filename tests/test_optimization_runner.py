import json,tempfile,unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock,patch
from kseo.workflows.serving import ServingRunner

class OptimizationRunnerTests(unittest.TestCase):
    def test_completed_optimization_does_not_deploy_final_or_run_stability(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);task=root/'task-input.json'
            task.write_text(json.dumps(dict(workflow='best',execution_phase='optimization',resources=dict(lock_dir=str(root/'locks'),keys=['cpu-fixture']))))
            runner=object.__new__(ServingRunner);runner.root=root/'run'
            runner.save=Mock();runner.event=Mock();runner.report=Mock();runner._search=Mock(return_value=True)
            runner._adapter=Mock(side_effect=AssertionError('final adapter must not run in optimization phase'))
            lease={}
            @contextmanager
            def resource(*a):yield lease
            with patch('kseo.workflows.serving.validate_contract',side_effect=lambda c:c),patch('kseo.workflows.serving.verify_assets'),patch('kseo.workflows.serving.resource_locks',resource):
                state=runner.run(task)
            self.assertEqual(state['status'],'OPTIMIZATION_COMPLETE')
            self.assertTrue(state['final_validation_deferred']);self.assertTrue(lease['clean'])
            runner._adapter.assert_not_called();runner._search.assert_called_once()
