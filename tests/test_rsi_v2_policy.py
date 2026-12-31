import copy
import unittest

from tools.rsi_v2_policy import digest, scope, step


def action(tag, gain=10, seconds=1000):
    return dict(id=tag, family=tag, gain=gain, probability=1, seconds=seconds,
                refute="下一次完整验证耗时回落且吞吐增量达到预期", probe=False, patch="patch-"+tag)


def simulate(state=None, trial=None, gain=0, cost=2000, cause="success", **kw):
    outcome = None
    if trial:
        pending = state["pending"]
        outcome = dict(receipt=pending["receipt"], patch=pending["action"]["patch"],
                       trial=trial, gain=gain, seconds=cost, cause=cause,
                       passed=cause == "success", parent_service=pending["parent_service"],
                       evidence=digest(["fixture", trial]))
    frame = dict(state=state, outcome=outcome, remaining=3000, parent_service="synthetic",
                 reserve_seconds=100, prior_digest=digest(state) if state else None,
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
        self.assertEqual(list(three["penalties"].values()), [1])
        four = simulate(three, "four")
        self.assertEqual(four["decision"]["update"]["kind"], "rollback")
        self.assertEqual(four["state"]["rules"], {})

    def test_tail_can_exclude_action_even_when_rate_is_high(self):
        one = simulate(simulate()["state"], "one", gain=20)["state"]
        two = simulate(one, "two", gain=20, remaining=1500)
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
            state = simulate(state, trial, gain=10, cost=990)["state"]
        probe = dict(action("probe", 0.1, seconds=100), probe=True)
        run = simulate(state, "three", gain=10, cost=990, actions=[action("A"), probe])
        self.assertEqual(run["decision"]["after"]["chosen"], "probe")

    def test_no_double_probability_discount(self):
        a = dict(action("A"), probability=0.5)
        first = simulate(actions=[a])["state"]
        one = simulate(first, "ok", gain=10, actions=[a])["state"]
        r = simulate(one, "err", gain=None, cause="service", actions=[a])
        update = r["decision"]["update"]
        self.assertEqual(update["rule"]["discount"], 1)
        self.assertEqual(r["decision"]["after"]["scores"][0]["rate"], 5 / 2000)

    def test_isolate_parent_and_probe(self):
        first = simulate()["state"]
        one = simulate(first, "1")["state"]
        two = simulate(one, "2", parent_service="different")
        self.assertEqual(two["decision"]["after"]["chosen"], "A")
        self.assertEqual(two["decision"]["changed"], False)
        probe = dict(action("A", seconds=200), probe=True)
        two = simulate(one, "2", actions=[probe])
        self.assertEqual(two["decision"]["after"]["scores"][0]["cost"], 200)
        self.assertNotEqual(scope("synthetic", probe), scope("synthetic", action("A")))

    def test_window_floor_and_state_binding(self):
        a = action("A", seconds=20)
        self.assertIsNone(simulate(actions=[a], remaining=999)["decision"]["after"]["chosen"])
        r = simulate(actions=[a], remaining=1000)
        self.assertEqual(r["decision"]["after"]["scores"][0]["cost"], 1000)
        with self.assertRaises(ValueError):
            simulate(r["state"], "late", remaining=1001)
        with self.assertRaises(ValueError):
            simulate(r["state"], "short", remaining=1, cost=899)
        with self.assertRaises(ValueError):
            simulate(r["state"], "forged", remaining=1, prior_digest="0" * 64)
        with self.assertRaises(ValueError):
            simulate(reserve_seconds=0)

    def test_rollback_is_local_and_success_clears_streak(self):
        pair = [action("A"), action("B", 6)]
        state = simulate(actions=[action("D")])["state"]
        state = simulate(state, "d1", actions=[action("D")])["state"]
        state = simulate(state, "d2", actions=pair)["state"]
        other = copy.deepcopy(state["rules"])
        self.assertEqual(len(other), 1)
        state = simulate(state, "a1")["state"]
        state = simulate(state, "a2")["state"]
        self.assertEqual(len(state["rules"]), 2)
        state = simulate(state, "b1", cost=1000)["state"]
        state = simulate(state, "b2", gain=7, cost=1000)["state"]
        self.assertEqual(set(state["penalties"].values()), {0})
        state = simulate(state, "b3", cost=1000)["state"]
        self.assertEqual(len(state["rules"]), 3)
        key = scope("synthetic", action("B"))
        other[key] = copy.deepcopy(state["rules"][key])
        r = simulate(state, "b4", cost=1000)
        self.assertEqual(r["decision"]["update"]["kind"], "rollback")
        self.assertEqual(r["state"]["rules"], other)

    def test_receipt_and_feedback_parent(self):
        state = simulate()["state"]
        pending = state["pending"]
        result = dict(receipt=pending["receipt"], patch=pending["action"]["patch"],
                      evidence=digest("test"), trial="foreign", gain=2, seconds=1000,
                      passed=True, cause="success", parent_service="other")
        with self.assertRaisesRegex(ValueError, "父服务"):
            simulate(state, outcome=result)
        with self.assertRaisesRegex(ValueError, "证据"):
            simulate(state, outcome=dict(result, parent_service="synthetic", evidence="bad"))


if __name__ == "__main__":
    unittest.main()
