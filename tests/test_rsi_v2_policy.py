import copy
import unittest

from tools.rsi_v2_policy import affinity, digest, displacement, similarity, step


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
        d = simulate(state, 't', actions=renamed)['decision']
        self.assertEqual(d['before']['chosen'], 'a')
        self.assertEqual(d['after']['chosen'], 'b')
        self.assertTrue(d['changed'])
        self.assertEqual(d['fixed'], d['before'])
        self.assertEqual(d['ablations'], {'t': 'a'})
        self.assertEqual(d['influence'], 't')
        weight = (1 - (0.10005 / 0.29995 + 1 / 3) / 3) ** 2
        self.assert_rates(d['after'], 0.1 / 1000 * 2 ** -0.5,
                          0.09995 / 1000 * 2 ** (-weight / (1 + weight)))
        for row in d['after']['scores']:
            self.assertEqual(row['fields'], [])
            self.assertFalse(row['effects'][0]['local'])

    def test_direction_scale_and_tail(self):
        field = 'parameter/x'
        features = {digest(tag): [field] for tag in 'ab'}
        changes = {digest('a'): {field: 0.5}, digest('b'): {field: -0.5}}
        state = simulate(features=features, changes=changes)['state']
        options = [action('a', family='other', patch=digest('c')), action('b', 0.09)]
        current = {digest('c'): [field], digest('b'): [field]}
        edits = {digest('c'): {field: 0.4}, digest('b'): {field: -0.5}}
        run = simulate(state, 'miss', gain=None, cause='service', cost=1200,
                       actions=options, features=current, changes=edits)
        d = run['decision']
        self.assertEqual([d[k]['chosen'] for k in ('before', 'after', 'fixed')], ['a', 'b', 'a'])
        self.assert_rates(d['after'], 0.1 / 1200 * 2 ** (-0.8 / 1.8), 0.09 / 1000)
        self.assertEqual([r['cost'] for r in d['after']['scores']], [1200, 1000])
        self.assertEqual(d['ablations'], {'miss': 'a'})
        self.assertEqual(displacement(4, 8), 0.5)
        self.assertEqual(displacement(4, 2), -0.5)
        self.assertIsInstance(displacement(True, 1), str)
        self.assertEqual(affinity(0.5, 0.125), 0.25)
        self.assertEqual(affinity(0.5, -0.5), 0)
        self.assertEqual(affinity(digest('u'), digest('v')), 0)
        x = dict(fields=['f', 'g'], changes={'f': 1, 'g': 1})
        y = dict(fields=['f'], changes={'f': 1})
        self.assertEqual(similarity(x, y), (0.5, False))
        with self.assertRaises(ValueError):
            simulate(features=features, changes={digest('a'): {field: False}})

    def test_rollback_and_isolation(self):
        opts = dict(features=fields())
        state = simulate(**opts)['state']
        run = simulate(state, 'first', **opts)
        d = run['decision']
        a, b = 0.1 / 1000, 0.09 / 1000
        self.assert_rates(d['after'], a * 2 ** (-1 / 3), b)
        self.assertEqual(d['influence'], 'first')
        run = simulate(run['state'], 'second', gain=0.09, **opts)
        self.assertEqual(run['state']['penalties']['first'], 0)
        self.assertEqual(run['decision']['before'], d['after'])
        self.assertEqual(run['decision']['ablations'], {'first': 'a', 'second': 'b'})
        pair = [action('a'), action('b', 0.09, patch=digest('b-z'))]
        changed = {digest('a'): ['parameter/x'], digest('b-z'): ['parameter/z']}
        run = simulate(run['state'], 'third', actions=pair, features=changed,
                       cause='service', gain=None)
        fourth = run['state']
        self.assertEqual(fourth['penalties']['first'], 1)
        self.assertEqual(fourth['pending']['influence'], 'first')
        self.assertTrue(run['decision']['exploration_slot'])
        self.assert_rates(run['decision']['after'], a * 2 ** (-1 / 3), b)
        last = simulate(fourth, 'fourth', **opts)
        d = last['decision']
        self.assertEqual(d['update']['kind'], 'rollback')
        self.assertEqual(set(last['state']['penalties']), {'second', 'third'})
        self.assertEqual(d['update']['removed']['trial'], 'first')
        self.assert_rates(d['before'], a * 2 ** (-1 / 3), b * 2 ** -0.25)
        self.assert_rates(d['after'], a, b * 2 ** -0.25)
        self.assert_rates(d['fixed'], a, b)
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
        legacy = simulate(state, 'late', cost=2100, gain=0.1, remaining=1500, features=fields())
        ranking = legacy['decision']['after']
        row = ranking['scores'][0]
        self.assertEqual(row['effects'][0]['weight'], 0.5)
        self.assertFalse(row['effects'][0]['local'])
        self.assertEqual(row['cost'], 1000)
        self.assertTrue(row['fits'])
        self.assertEqual(ranking['chosen'], 'a')
        for kw in [dict(parent_service='new'), dict(actions=[action('a', probe=True)])]:
            d = simulate(state, 'other', **kw)['decision']
            self.assertEqual(d['after'], d['fixed'])

        changes = {digest('a'): {'parameter/x': 0.5}, digest('b'): {'parameter/y': 0.5}}
        full = simulate(features=fields(), changes=changes)['state']
        late = simulate(full, 'late', cost=2100, gain=0.1, remaining=1500,
                        features=fields(), changes=changes)
        self.assertFalse(late['decision']['after']['scores'][0]['fits'])
        self.assertEqual(late['decision']['after']['chosen'], 'b')
        d = late['decision']
        self.assertEqual([d[k]['chosen'] for k in ('before', 'after', 'fixed')], ['a', 'b', 'a'])
        self.assertEqual([r['cost'] for r in d['after']['scores']], [2100, 1000])
        self.assertEqual([r['effects'][0]['weight'] for r in d['after']['scores']], [1, 0])
        self.assertEqual([r['effects'][0]['local'] for r in d['after']['scores']], [True, False])
        self.assertTrue(d['after']['scores'][1]['fits'])
        self.assert_rates(d['after'], 0.1 / 2100, 0.09 / 1000)
        self.assertEqual(d['ablations'], {'late': 'a'})
        self.assertEqual(d['influence'], 'late')
        self.assertEqual(late['state']['pending']['action']['id'], 'b')

    def test_tail_threshold_and_budget(self):
        field = 'parameter/x'
        state = simulate(actions=[action('a')], features={digest('a'): [field]},
                         changes={digest('a'): {field: 0.5}})['state']
        actions = [action('near', 0.21), action('far', 0.09), action('reverse', 0.08)]
        features = {a['patch']: [field] for a in actions}
        changes = {digest('near'): {field: 0.375}, digest('far'): {field: 0.25},
                   digest('reverse'): {field: -0.5}}
        for remaining, fits, chosen in [(2100, [True, True, True], 'near'),
                                        (2099, [False, True, True], 'far'),
                                        (1000, [False, True, True], 'far'),
                                        (999, [False, False, False], None)]:
            with self.subTest(remaining=remaining):
                run = simulate(state, 'tail', gain=0.1, cost=2100, remaining=remaining,
                               actions=actions, features=features, changes=changes)
                d = run['decision']
                rows = d['after']['scores']
                self.assertEqual([r['effects'][0]['weight'] for r in rows], [0.75, 0.5, 0])
                self.assertEqual([r['effects'][0]['local'] for r in rows], [True, False, False])
                self.assertEqual([r['cost'] for r in rows], [2100, 1000, 1000])
                self.assertEqual([r['fits'] for r in rows], fits)
                self.assertEqual(d['after']['chosen'], chosen)
                self.assertEqual(d['before'], d['fixed'])
                self.assertEqual(d['fixed']['chosen'], 'near' if remaining >= 1000 else None)
                pending = run['state']['pending']
                if chosen is None:
                    self.assertIsNone(pending)
                else:
                    self.assertEqual(pending['action']['id'], chosen)
                    self.assertEqual(pending['budget'], 2100 if chosen == 'near' else 1000)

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
