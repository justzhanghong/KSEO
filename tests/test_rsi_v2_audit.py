import hashlib
import tempfile
import unittest
from pathlib import Path

from tools import rsi_v2_audit as audit
from tools import rsi_v2_traces as traces


class AuditTest(unittest.TestCase):
    def test_disjoint_categories(self):
        pairs = [(None, None), ("x", None), (None, "x"), ("x", "x"), ("x", "y")]
        self.assertEqual([audit.category(a, b, [1]) for a, b in pairs],
                         ["unaffordable", "lost_dispatch", "new_dispatch", "same", "strict_switch"])
        self.assertEqual(audit.category(None, None, []), "empty_stop")

    def test_failures_and_probes(self):
        proposal = dict(probe=True)
        self.assertEqual(audit.result_type(proposal, None), "probe_unresolved")
        for cause in ("external", "service"):
            status = audit.result_type(proposal, dict(cause=cause, passed=False))
            self.assertEqual(status, "probe_" + cause)
        self.assertEqual(audit.result_type(dict(probe=False), dict(passed=True, gain=0)), "formal_nonpositive")

    def test_ledger_and_cutoff(self):
        with tempfile.TemporaryDirectory() as t:
            folder = Path(t).resolve()
            artifact = {"example": 1}
            patch = hashlib.sha256(traces.encode(artifact)).hexdigest()
            action = dict(id="a", family="test", gain=.1, probability=1, seconds=950,
                          probe=False, patch=patch, refute="仅合成数据")
            request = dict(protocol="1"*64, parent_service="2"*64, observation="3"*64,
                           actions=[action], artifacts={patch:artifact}, remaining=2500,
                           reserve_seconds=100, outcome=None)
            a = traces.transact(folder, request)
            check = audit.inspect(folder, a["head"])
            self.assertEqual(check["results"], {"formal_unresolved": 1})
            outcome = {k:v for k,v in a["selected"].items() if k != "probe"}
            outcome.update(passed=True, cause="success", seconds=950, trial="one", gain=.15, evidence="4"*64)
            req = dict(request, remaining=520, outcome=outcome)
            second = traces.transact(folder, req, a["head"])
            with self.assertRaises(ValueError):
                audit.inspect(folder, a["head"])
            result = audit.inspect(folder, second["head"])
            self.assertEqual(result["results"], {"formal_positive":1, "no_dispatch":1})
            self.assertEqual(result["decisions"], {"same":1, "unaffordable":1})
            self.assertEqual(result["totals"]["formal_switch_positive"], 0)
            self.assertEqual(result["totals"]["excluded"], 1)
            self.assertEqual(result["totals"]["rules_changed"], 1)
