import unittest
from unittest.mock import Mock
from kseo.workflows.serving import ServingRunner

class Day0PriorityTests(unittest.TestCase):
    def test_new_business_delivery_collects_conclusion_tests_before_remaining_cases(self):
        runner=object.__new__(ServingRunner)
        runner.config=dict(workflow='day0',business_contract_asset='business',assets=dict(business=dict(path='/external/frozen.json')))
        runner.state=dict(results={});runner._adapter=Mock()
        runner._launch_conclusion_tests('http://fixture/v1/messages')
        self.assertEqual(runner._adapter.call_args.args[0],'launch_conclusion_tests')
        runner.state['results']['launch_conclusion_tests']={'passed':True}
        runner._launch_conclusion_tests('http://fixture/v1/messages');self.assertEqual(runner._adapter.call_count,1)
    def test_best_final_and_legacy_day0_do_not_gain_an_unfrozen_test_stage(self):
        for config in [dict(workflow='day0'),dict(workflow='best',business_contract_asset='business')]:
            runner=object.__new__(ServingRunner);runner.config=config;runner.state=dict(results={});runner._adapter=Mock()
            runner._launch_conclusion_tests('http://fixture');runner._adapter.assert_not_called()
