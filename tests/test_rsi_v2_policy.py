import copy
import unittest

from tools.rsi_v2_policy import step


def action(tag, gain=10, seconds=100):
    return dict(id=tag, family=tag, gain=gain, probability=1, seconds=seconds,
                refute="下一次完整验证耗时回落且吞吐增量达到预期", probe=False, patch="patch-"+tag)


def simulate(state=None, trial=None, gain=0, cost=200, cause="success", **kw):
    outcome = None
    if trial:
        pending = state["pending"]
        outcome = dict(receipt=pending["receipt"], patch=pending["action"]["patch"],
                       trial=trial, gain=gain, seconds=cost, cause=cause,
                       passed=cause == "success")
    frame = dict(state=state, outcome=outcome, remaining=300, parent_service="synthetic",
                 actions=[action("A"), action("B", 6)])
    return step({**frame, **kw})


class PolicyTest(unittest.TestCase):
    def test_observation_changes_behavior_after_two_errors(self):
        original = simulate()["state"]
        before = copy.deepcopy(original)
        one = simulate(original, "one")["state"]
        self.assertEqual(original, before)
        self.assertEqual(one["rules"], {})
        two = simulate(one, "two")
        self.assertEqual(two["decision"]["update"]["evidence"], ["one", "two"])
        self.assertEqual(two["decision"]["before"]["chosen"], "A")
        self.assertEqual(two["decision"]["after"]["chosen"], "B")
        self.assertEqual(simulate(one, "two"), two)
        three = simulate(two["state"], "three")["state"]
        self.assertEqual(three["penalties"], 1)
        four = simulate(three, "four")
        self.assertEqual(four["decision"]["update"]["kind"], "rollback")
        self.assertEqual(four["state"]["rules"], {})

    def test_tail_can_exclude_action_even_when_rate_is_high(self):
        one = simulate(simulate()["state"], "one", gain=20)["state"]
        two = simulate(one, "two", gain=20, remaining=150)
        self.assertEqual(two["decision"]["after"]["chosen"], "B")
        self.assertEqual(simulate(remaining=90)["decision"]["after"]["chosen"], None)

    def test_scoped_feedback_and_trial_identity(self):
        state = simulate()["state"]
        skipped = simulate(state, "one", None, cause="external")["state"]
        self.assertEqual(skipped["history"], {})
        with self.assertRaises(ValueError):
            simulate(skipped, "one")
        with self.assertRaises(ValueError):
            simulate(state, "two", 5, cause="service")
        with self.assertRaises(ValueError):
            simulate(foreign_result=1)
        with self.assertRaises(ValueError):
            simulate(actions=[action("A"), action("A")])
        with self.assertRaises(ValueError):
            simulate(remaining=float("nan"))

    def test_reserve_unseen_probe_and_break_ties(self):
        state = simulate(actions=[action("B"), action("A")])["state"]
        self.assertEqual(state["pending"]["action"]["id"], "A")
        for trial in ["one", "two"]:
            state = simulate(state, trial, gain=10, cost=90)["state"]
        probe = dict(action("probe", 0.1), probe=True)
        run = simulate(state, "three", gain=10, cost=90, actions=[action("A"), probe])
        self.assertEqual(run["decision"]["after"]["chosen"], "probe")


if __name__ == "__main__":
    unittest.main()
