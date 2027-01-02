import copy
import unittest

from tools.rsi_v2_policy import digest, step


def action(tag, gain=0.1, **kw):
    base = dict(id=tag, family=tag, gain=gain, probability=1, seconds=1000,
                refute='完整验证未达到预测', probe=False, patch=digest(tag))
    return {**base, **kw}


def simulate(state=None, trial=None, gain=0, cost=1000, cause='success', **kw):
    result = None
    if trial:
        pending = state['pending']
        result = dict(receipt=pending['receipt'], patch=pending['action']['patch'],
                      trial=trial, gain=gain, seconds=cost, cause=cause,
                      passed=cause == 'success', parent_service=pending['parent_service'],
                      evidence=digest(['fixture', trial]))
    frame = dict(state=state, outcome=result, remaining=30000, parent_service='synthetic',
                 reserve_seconds=100, prior_digest=digest(state) if state else None,
                 actions=[action('a'), action('b', 0.09)])
    return step({**frame, **kw})


def fields():
    return {digest('a'): ['parameter/x'], digest('b'): ['parameter/y']}


class PolicyTest(unittest.TestCase):
    def assert_rates(self, ranking, a_rate, b_rate):
        rates = {row['id']: row['rate'] for row in ranking['scores']}
        self.assertEqual(set(rates), {'a', 'b'})
        self.assertAlmostEqual(rates['a'], a_rate, delta=1e-15)
        self.assertAlmostEqual(rates['b'], b_rate, delta=1e-15)

    def test_activation_and_receipt(self):
        first = simulate(features=fields())['state']
        saved = copy.deepcopy(first)
        second = simulate(first, 'one', features=fields())
        self.assertEqual(first, saved)
        self.assertEqual(second, simulate(first, 'one', features=fields()))
        d = second['decision']
        self.assertEqual([d[k]['chosen'] for k in ('before', 'after', 'fixed')], ['a', 'b', 'a'])
        self.assertEqual(d['influence'], 'one')
        self.assertEqual(d['ablations'], {'one': 'a'})
        third = simulate(second['state'], 'two', gain=0.01, actions=[])
        sample = next(iter(third['state']['history'].values()))[-1]
        self.assertEqual(sample['receipt'], d['receipt'])
        self.assertEqual(sample['actual'], 0.01)
        self.assertIsNone(third['state']['pending'])
        with self.assertRaises(ValueError):
            simulate(third['state'])

    def test_same_family_forecast_transfer(self):
        pair = [action('a', 0.2, probability=0.5), action('b', 0.09995, family='a')]
        first = simulate(actions=pair)
        state = first['state']
        self.assertEqual(state['pending']['action']['id'], 'a')
        self.assert_rates(first['decision']['after'], 0.1 / 1000, 0.09995 / 1000)
        renamed = [dict(a, family='new') for a in pair]
        r = simulate(state, 't', actions=renamed)['decision']
        self.assertEqual(r['before']['chosen'], 'a')
        self.assertEqual(r['after']['chosen'], 'b')
        self.assertTrue(r['changed'])
        self.assertEqual(r['fixed'], r['before'])
        self.assertEqual(r['ablations'], {'t': 'a'})
        self.assertEqual(r['influence'], 't')
        self.assert_rates(r['before'], 0.1 / 1000, 0.09995 / 1000)
        q = ((2001 / 11998) ** 2 + (1 / 6) ** 2) / 6
        self.assert_rates(r['after'], 0.1 / 1000 * 2 ** (-(0.5 + q) / (1.5 + q)),
                          0.09995 / 1000 * 2 ** (-(0.5 - q) / (1.5 - q)))
        for row in r['after']['scores']:
            self.assertEqual(row['fields'], [])
            self.assertFalse(row['effects'][0]['local'])

    def test_rollback_and_isolation(self):
        h, l = 0.5 + 1 / 8664, 0.5 - 1 / 8664
        a, b = 0.1 / 1000, 0.09 / 1000
        first = simulate(features=fields())
        state = first['state']
        self.assertEqual(state['pending']['action']['id'], 'a')
        self.assert_rates(first['decision']['after'], a, b)
        run = simulate(state, 'first', features=fields())
        second = run['state']
        d = run['decision']
        self.assert_rates(d['before'], a, b)
        self.assert_rates(d['after'], a * 2 ** (-(1 + h) / (2 + h)), b * 2 ** (-l / (1 + l)))
        self.assertEqual(d['after']['chosen'], 'b')
        self.assertEqual(d['ablations'], {'first': 'a'})
        self.assertEqual(second['pending']['influence'], 'first')
        run = simulate(second, 'second', features=fields(), gain=0.09)
        third = run['state']
        self.assertEqual(third['penalties']['first'], 0)
        self.assertEqual(run['decision']['before'], d['after'])
        self.assert_rates(run['decision']['after'], a * 2 ** (-(1 + h) / 3), b * 2 ** (-l / 3))
        self.assertEqual(run['decision']['after']['chosen'], 'b')
        self.assertEqual(run['decision']['ablations'], {'first': 'a', 'second': 'b'})
        self.assertEqual(third['pending']['influence'], 'first')

        # 新补丁改动 z，避免把 y 的局部失败折扣带给下一次派发的 b。
        pair = [action('a'), action('b', 0.09, patch=digest('b-z'))]
        changed_fields = {digest('a'): ['parameter/x'], digest('b-z'): ['parameter/z']}
        run = simulate(third, 'third', actions=pair, features=changed_fields,
                       cause='service', gain=None)
        fourth = run['state']
        self.assertEqual(fourth['penalties']['first'], 1)
        self.assertEqual(fourth['pending']['influence'], 'first')
        d = run['decision']
        self.assertTrue(d['exploration_slot'])
        self.assert_rates(d['fixed'], a, b)
        self.assert_rates(d['before'], a * 2 ** (-(1 + h) / 3), b * 2 ** (-l / 2))
        self.assert_rates(d['after'], a * 2 ** (-2 / (3 + l)), b * 2 ** (-1 / (2 + h)))
        self.assertEqual(d['after']['chosen'], 'b')
        self.assertEqual(d['ablations'], {'first': 'a', 'second': 'b', 'third': 'b'})
        self.assertEqual(d['influence'], 'first')
        last = simulate(fourth, 'fourth', features=fields())
        self.assertEqual(last['decision']['update']['kind'], 'rollback')
        self.assertEqual(set(last['state']['penalties']), {'second', 'third'})
        d = last['decision']
        self.assertEqual(d['update']['removed']['trial'], 'first')
        self.assert_rates(d['before'], a * 2 ** (-2 / (3 + l)), b * 2 ** (-2 / (4 + h)))
        self.assert_rates(d['after'], a * 2 ** (-l / (1 + 2 * l)),
                          b * 2 ** (-(1 + h) / (3 + 2 * h)))
        self.assert_rates(d['fixed'], a, b)
        self.assertEqual([d[k]['chosen'] for k in ('before', 'after', 'fixed')], ['a', 'a', 'a'])
        self.assertEqual(d['ablations'], {'second': 'a', 'third': 'a'})
        self.assertIsNone(d['influence'])
        group = d['update']['scope']
        self.assertEqual([r['trial'] for r in last['state']['rules'][group]], ['second', 'third'])
        history = last['state']['history'][group]
        self.assertEqual([s['trial'] for s in history], ['first', 'second', 'third', 'fourth'])
        self.assertEqual([(s['influence'], s['passed'], s['actual']) for s in history[-2:]],
                         [('first', False, 0), ('first', True, 0)])

        for options in [dict(parent_service='new'),
                        dict(actions=[action('a', probe=True), action('b', 0.09, probe=True)])]:
            isolated = simulate(fourth, 'fourth', features=fields(), **options)['decision']
            self.assertEqual(isolated['update'], d['update'])
            self.assertEqual(isolated['before'], isolated['fixed'])
            self.assertEqual(isolated['after'], isolated['fixed'])
            self.assert_rates(isolated['after'], a, b)
            self.assertEqual(isolated['after']['chosen'], 'a')
            self.assertEqual(isolated['ablations'], {})
            self.assertIsNone(isolated['influence'])
        tied = [action('b', probe=True), action('a', probe=True)]
        tie = simulate(fourth, 'fourth', actions=tied, features=fields())['decision']
        for key in ('before', 'after', 'fixed'):
            self.assert_rates(tie[key], a, a)
            self.assertEqual(tie[key]['chosen'], 'a')

    def test_no_forced_change_and_tail(self):
        state = simulate(features=fields())['state']
        one = simulate(state, 'one', actions=[action('a')], features={digest('a'): ['parameter/x']})
        self.assertFalse(one['decision']['changed'])
        late = simulate(state, 'late', cost=2100, gain=0.1, remaining=1500, features=fields())
        self.assertFalse(late['decision']['after']['scores'][0]['fits'])
        self.assertEqual(late['decision']['after']['chosen'], 'b')
        for kw in [dict(parent_service='new'), dict(actions=[action('a', probe=True)])]:
            d = simulate(state, 'other', **kw)['decision']
            self.assertEqual(d['after'], d['fixed'])

    def test_budget_and_exploration(self):
        self.assertIsNone(simulate(remaining=999)['state']['pending'])
        state = simulate(actions=[action('b'), action('a')])['state']
        for tag in ('one', 'two'):
            state = simulate(state, tag, gain=0.1)['state']
        probe = action('p', 0.001, probe=True, seconds=80)
        run = simulate(state, 'three', gain=0.1, actions=[action('a'), probe])
        self.assertEqual(run['decision']['after']['chosen'], 'p')
        self.assertEqual(run['decision']['fixed']['chosen'], 'p')

    def test_failure_and_integrity(self):
        state = simulate()['state']
        other = simulate(state, 'one', None, cause='external')['state']
        self.assertEqual(other['history'], {})
        with self.assertRaises(ValueError):
            simulate(other, 'one')
        for kwargs in [dict(cost=899), dict(remaining=30001), dict(prior_digest='bad'),
                       dict(gain=1, cause='service'), dict(reserve_seconds=0),
                       dict(actions=[action('a'), action('a')]), dict(remaining=float('nan'))]:
            with self.assertRaises(ValueError):
                simulate(state, 'x', **kwargs)
        p = state['pending']
        result = dict(receipt=p['receipt'], patch=p['action']['patch'], trial='t', seconds=1000,
                      cause='success', passed=True, gain=0, parent_service='synthetic', evidence=digest('t'))
        for k in ('receipt', 'parent_service', 'patch', 'evidence'):
            with self.assertRaises(ValueError):
                simulate(state, outcome=dict(result, **{k: 'bad'}))

    def test_window_and_no_duplicate_probability(self):
        a = action('a', probability=0.5)
        state = simulate(actions=[a])['state']
        for i in range(10):
            result = simulate(state, str(i), gain=0.05, actions=[a])
            state = result['state']
        self.assertEqual(len(next(iter(state['rules'].values()))), 8)
        self.assertEqual(result['decision']['after']['scores'][0]['rate'], 0.05 / 1000)
        self.assertNotIn('0', state['penalties'])


if __name__ == '__main__':
    unittest.main()
