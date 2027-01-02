"""KSEO-RSI rsi-v2.2 纯函数选案与反馈校准。"""
import copy
import hashlib
import json
import math
import sys


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def number(x):
    return type(x) in (float, int) and abs(x) <= sys.float_info.max and math.isfinite(x)


def initial():
    return dict(version='rsi-v2.2', rules={}, seen=[], evidence=[], history={},
                visited=[], penalties={}, pending=None, remaining=43200)


def scope(parent, action):
    return digest([parent, action['family'], action['probe']])


def domain(parent, action):
    return digest([parent, action['probe']])


def validate(action):
    fields = {'id', 'family', 'gain', 'probability', 'seconds', 'probe', 'refute', 'patch'}
    require(type(action) is dict and set(action) == fields, '候选字段不符')
    for k in ('id', 'family', 'refute', 'patch'):
        require(type(action[k]) is str and action[k].strip(), k)
    for k in ('gain', 'probability', 'seconds'):
        require(number(action[k]), k)
    require(0 <= action['probability'] <= 1 and action['seconds'] > 0, '概率或耗时无效')
    require(type(action['probe']) is bool, '探测标记无效')


def expected(a):
    return max(0, a['gain']) * a['probability']


def contrast(x, y):
    scale = max(abs(x), abs(y))
    if not scale:
        return 0.0
    u, v = x / scale, y / scale
    return (u - v) / (abs(u) + abs(v))


def displacement(old, new):
    if number(old) and number(new) and old != new:
        scale = max(1, abs(old), abs(new))
        delta = new / scale - old / scale
        if delta:
            return delta
    return digest([old, new])


def profiles(actions, features, changes):
    result = {}
    for a in actions:
        vector = [a[k] for k in ('gain', 'probability', 'seconds')]
        patch = a['patch']
        result[a['id']] = dict(vector=vector, fields=features.get(patch, []),
                               changes=changes.get(patch, {}))
    return result


def affinity(x, y):
    if x is None or y is None:
        return 0.5
    if type(x) is str or type(y) is str:
        return float(x == y)
    if (x > 0) != (y > 0):
        return 0.0
    return min(abs(x), abs(y)) / max(abs(x), abs(y))


def similarity(profile, rule):
    left, right = set(profile['fields']), set(rule['fields'])
    if not left or not right:
        distances = [abs(contrast(x, y)) for x, y in zip(profile['vector'], rule['vector'])]
        return max(0.0, 1 - math.fsum(distances) / 3) ** 2, False
    common = sorted(left & right)
    weights = [affinity(profile['changes'].get(k), rule['changes'].get(k)) for k in common]
    weight = math.fsum(weights) / len(left | right)
    return weight, left == right and weight >= 0.75


def score(a, profile, rules, parent, reserve, remaining, visited):
    minimum = 0 if a['probe'] else 900 + reserve
    cost = max(minimum, a['seconds'])
    effects = []
    for rule in rules.get(domain(parent, a), []):
        weight, local = similarity(profile, rule)
        effects.append(dict(trial=rule['trial'], weight=weight, local=local, error=rule['error']))
        if local:
            cost = max(cost, rule['tail'])
    total = math.fsum(e['weight'] for e in effects)
    shift = math.fsum(e['weight'] * e['error'] for e in effects) / (1 + total)
    factor = 2.0 ** shift
    rate = expected(a) / cost * factor
    require(number(rate) and number(cost), '排序数值越界')
    return dict(id=a['id'], cost=cost, rate=rate, fits=cost <= remaining,
                probe=a['probe'] and scope(parent, a) not in visited and cost < 900,
                factor=factor, effects=effects, **profile)


def rank(actions, rules, remaining, explore, visited, parent, reserve, context):
    rows = [score(a, context[a['id']], rules, parent, reserve, remaining, visited) for a in actions]
    allowed = [r for r in rows if r['fits']]
    probes = [r for r in allowed if r['probe']]
    if explore and probes:
        best = min(probes, key=lambda r: (r['cost'], -r['rate'], r['id']))
    else:
        best = min(allowed, key=lambda r: (-r['rate'], r['id']), default=None)
    return dict(chosen=best['id'] if best else None, scores=rows)


def feedback(state, result):
    pending = state['pending']
    if pending is None:
        require(result is None and not state['seen'], '没有对应的已派发动作')
        return dict(kind='initial')
    fields = {'receipt', 'trial', 'passed', 'gain', 'seconds', 'cause', 'patch', 'parent_service', 'evidence'}
    require(type(result) is dict and set(result) == fields, '反馈合同不符')
    a = pending['action']
    parent = pending['parent_service']
    require(result['receipt'] == pending['receipt'], '反馈与决策不符')
    require(result['parent_service'] == parent, '父服务不符')
    require(result['patch'] == a['patch'], '实际补丁与决策不符')
    proof = result['evidence']
    require(type(proof) is str and len(proof) == 64 and all(c in '0123456789abcdef' for c in proof), '证据摘要无效')
    require(proof not in state['evidence'], '重复消费证据')
    trial = result['trial']
    require(type(trial) is str and trial.strip() and trial not in state['seen'], '试验重复或无效')
    elapsed = result['seconds']
    require(number(elapsed) and elapsed > 0, '耗时无效')
    require(type(result['passed']) is bool, '缺少验收结果')
    require(result['cause'] in ('success', 'external', 'service'), '归因无效')
    if result['passed']:
        require(result['cause'] == 'success' and number(result['gain']), '收益无效')
        require(a['probe'] or elapsed >= 900, '正式计分窗不完整')
    else:
        require(result['cause'] != 'success' and result['gain'] is None, '失败不能记作收益')
    state['seen'].append(trial)
    state['evidence'].append(proof)
    state['pending'] = None
    if result['cause'] == 'external':
        return dict(kind='excluded', trial=trial)
    key = scope(parent, a)
    if key not in state['visited']:
        state['visited'].append(key)
    group = domain(parent, a)
    actual = result['gain'] if result['passed'] else 0
    predicted = expected(a)
    error = contrast(max(0, actual), predicted) if result['passed'] else -1.0
    sample = dict(trial=trial, predicted=predicted, actual=actual, seconds=elapsed,
                  budget=pending['budget'], parent=parent, patch=a['patch'], family=a['family'],
                  passed=result['passed'], receipt=pending['receipt'], evidence=proof,
                  probe=a['probe'], influence=pending['influence'], **pending['profile'])
    state['history'].setdefault(group, []).append(sample)
    blame = pending['influence']
    penalties = state['penalties']
    if blame is not None:
        penalties[blame] = penalties[blame] + 1 if actual <= 0 else 0
        if penalties[blame] >= 2:
            rows = state['rules'][group]
            removed = next(r for r in rows if r['trial'] == blame)
            rows.remove(removed)
            if not rows:
                del state['rules'][group]
            del penalties[blame]
            return dict(kind='rollback', trial=trial, scope=group, removed=removed)
    rule = dict(trial=trial, error=error, tail=elapsed, **pending['profile'])
    rows = state['rules'].setdefault(group, [])
    rows.append(rule)
    penalties[trial] = 0
    expired = None
    if len(rows) > 8:
        expired = rows.pop(0)
        del penalties[expired['trial']]
    return dict(kind='revise', scope=group, trial=trial, rule=rule, expired=expired,
                evidence=[trial], refute=a['refute'], predicted=predicted, actual=actual)


def step(frame):
    fields = {'state', 'outcome', 'actions', 'remaining', 'parent_service', 'reserve_seconds', 'prior_digest'}
    require(type(frame) is dict and fields <= set(frame) <= fields | {'features', 'changes'}, '输入字段不匹配')
    prior = frame['state']
    require(frame['prior_digest'] == (None if prior is None else digest(prior)), '上次状态摘要不符')
    state = initial() if prior is None else copy.deepcopy(prior)
    require(type(state) is dict and set(state) == set(initial()) and state['version'] == 'rsi-v2.2', '状态版本不符')
    require(prior is None or state['pending'] is not None, '决策链已关闭')
    parent = frame['parent_service']
    require(type(parent) is str and parent.strip(), '需要父服务')
    reserve, remaining = frame['reserve_seconds'], frame['remaining']
    require(number(reserve) and reserve > 0, '需要预留时间')
    require(number(remaining) and 0 <= remaining <= state['remaining'] <= 43200, '剩余时间无效')
    actions = frame['actions']
    require(type(actions) is list, '候选列表')
    for a in actions:
        validate(a)
    require(len({a['id'] for a in actions}) == len(actions), '候选 ID 重复')
    require(len({a['patch'] for a in actions}) == len(actions), '补丁重复')
    features = frame.get('features', {})
    changes = frame.get('changes', {})
    require(type(features) is dict and set(features) <= {a['patch'] for a in actions}, '字段索引不符')
    require(type(changes) is dict and set(changes) <= set(features), '差异索引不符')
    for patch, values in features.items():
        require(type(values) is list and all(type(k) is str and k for k in values)
                and values == sorted(set(values)), '字段集合无效')
        if patch in changes:
            diff = changes[patch]
            require(type(diff) is dict and sorted(diff) == values, '差异字段不符')
            for value in diff.values():
                require((number(value) and 0 < abs(value) <= 2) or
                        (type(value) is str and len(value) == 64 and
                         all(c in '0123456789abcdef' for c in value)), '差异值无效')
    context = profiles(actions, features, changes)
    previous = copy.deepcopy(state['rules'])
    update = feedback(state, frame['outcome'])
    state['remaining'] = remaining
    explore = (len(state['seen']) + 1) % 4 == 0
    args = (remaining, explore, state['visited'], parent, reserve, context)
    rules = state['rules']
    old = rank(actions, previous, *args)
    new = rank(actions, rules, *args)
    fixed = rank(actions, {}, *args)
    ablations = {}
    chosen = new['chosen']
    selected = next((a for a in actions if a['id'] == chosen), None)
    groups = sorted({domain(parent, a) for a in actions})
    for group in groups:
        for rule in rules.get(group, []):
            reduced = dict(rules)
            reduced[group] = [r for r in rules[group] if r != rule]
            ablations[rule['trial']] = rank(actions, reduced, *args)['chosen']
    pivotal = [t for t, choice in ablations.items() if choice != chosen]
    influence = None
    if selected and len(pivotal) == 1:
        group = domain(parent, selected)
        if any(r['trial'] == pivotal[0] for r in rules.get(group, [])):
            influence = pivotal[0]
    decision = dict(service=parent, input=digest(frame), previous=digest(previous), active=digest(rules),
                    update=update, before=old, after=new, fixed=fixed, changed=old['chosen'] != chosen,
                    exploration_slot=explore, influence=influence, ablations=ablations)
    decision['receipt'] = digest(decision)
    if selected:
        row = next(r for r in new['scores'] if r['id'] == chosen)
        state['pending'] = dict(receipt=decision['receipt'], action=copy.deepcopy(selected),
                                parent_service=parent, influence=influence, budget=row['cost'],
                                profile=copy.deepcopy(context[chosen]))
    return dict(decision=decision, state=state, state_digest=digest(state))


def unique(items):
    obj = dict(items)
    require(len(obj) == len(items), '字段重复')
    return obj


if __name__ == '__main__':
    print(json.dumps(step(json.load(sys.stdin, object_pairs_hook=unique)), ensure_ascii=False, allow_nan=False))
