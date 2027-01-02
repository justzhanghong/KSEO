"""控制端登记与独立重放。证据来源由外部台账核验。"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

if __package__:
    from . import rsi_v2_policy as policy
else:
    import rsi_v2_policy as policy


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      sort_keys=True, separators=(',', ':')).encode()


def pairs(items):
    return policy.unique(items)


def decode(raw):
    item = json.loads(raw, object_pairs_hook=pairs)
    encode(item)
    return item


def check_sha(value):
    policy.require(type(value) is str and len(value) == 64 and
                   all(c in '0123456789abcdef' for c in value), '摘要无效')
    return value


def implementation():
    paths = [Path(__file__), Path(policy.__file__)]
    return policy.digest({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths})


def parameter_changes(artifact, parent):
    params = artifact.get('parameters')
    policy.require(type(params) is dict and set(params) == set(parent), '父参数与候选不匹配')
    changes = {}
    for key in sorted(params):
        if encode(params[key]) != encode(parent[key]):
            changes['parameter/' + key] = policy.displacement(parent[key], params[key])
    diff = artifact.get('diff', '')
    policy.require(type(diff) is str, '源码差异无效')
    if diff.strip():
        changes['source'] = policy.digest(diff)
    return changes


def changed_fields(artifact, parent):
    return sorted(parameter_changes(artifact, parent))


def transition(request, prior, previous):
    fields = {'parent_service', 'remaining', 'reserve_seconds', 'outcome',
              'actions', 'observation', 'artifacts', 'protocol'}
    policy.require(type(request) is dict and set(request) in (fields, fields | {'parent_parameters'}), '输入合同不符')
    for name in ('parent_service', 'observation', 'protocol'):
        check_sha(request[name])
    artifacts, actions = request['artifacts'], request['actions']
    policy.require(type(artifacts) is dict and type(actions) is list, '候选列表')
    policy.require(len(artifacts) == len(actions), '候选与补丁数不符')
    features, changes = {}, {}
    if 'parent_parameters' in request:
        policy.require(type(request['parent_parameters']) is dict, '父参数无效')
    for action in actions:
        policy.validate(action)
        proof = check_sha(action['patch'])
        policy.require(proof in artifacts and type(artifacts[proof]) is dict and
                       hashlib.sha256(encode(artifacts[proof])).hexdigest() == proof, '补丁内容不匹配')
        artifact = artifacts[proof]
        if 'parent' in artifact:
            policy.require(artifact['parent'] == request['parent_service'], '补丁父服务不符')
        if 'parent_parameters' in request:
            policy.require(artifact.get('parent') == request['parent_service'], '补丁父服务不符')
            changes[proof] = parameter_changes(artifact, request['parent_parameters'])
            features[proof] = sorted(changes[proof])
    policy.require({a['patch'] for a in actions} == set(artifacts), '补丁绑定重复或遗漏')
    prior_state = prior['state'] if prior else None
    if prior:
        policy.require(prior['protocol'] == request['protocol'], '负载合同被替换')
        policy.require(prior_state['pending'] is not None, '决策链已关闭')
    frame = {k: request[k] for k in ('parent_service', 'actions', 'outcome', 'remaining', 'reserve_seconds')}
    frame.update(state=prior_state, prior_digest=prior['state_digest'] if prior else None,
                 features=features, changes=changes)
    result = policy.step(frame)
    choice = result['state']['pending']
    selected = None
    if choice:
        selected = dict(patch=choice['action']['patch'], receipt=choice['receipt'],
                        parent_service=request['parent_service'], probe=choice['action']['probe'])
    report = dict(previous=previous, protocol=request['protocol'], selected=selected,
                  observation=request['observation'], **result)
    return dict(implementation=implementation(), request=request, response=report)


def walk(directory):
    prior = previous = None
    revisions = changes = measured_changes = reversions = 0
    evidence = set()
    seq = 0
    for path in sorted(directory.glob('*.json')):
        policy.require(path.name == f'{seq:08d}.json' and path.is_file()
                       and not path.is_symlink(), '序号缺失或路径重定向')
        row = decode(path.read_bytes())
        req = row['request']
        expected = transition(req, prior, previous)
        policy.require(encode(expected) == encode(row), '记录与重放不一致')
        outcome = req['outcome']
        if outcome is not None:
            policy.require(outcome['evidence'] not in evidence, '重复消费证据')
            evidence.add(outcome['evidence'])
            before = prior['decision']
            if (before['changed'] and before['update']['kind'] == 'revise'
                    and not prior['selected']['probe'] and outcome['passed']
                    and outcome['cause'] == 'success'):
                measured_changes += 1
        previous = policy.digest(row)
        prior = row['response']
        decision = prior['decision']
        revisions += decision['update']['kind'] == 'revise'
        reversions += decision['update']['kind'] == 'rollback'
        changes += decision['changed']
        seq += 1
    stats = dict(records=seq, revisions=revisions, reversions=reversions,
                 changed=changes, changed_with_pass_receipt=measured_changes,
                 previous=previous, pending=prior['selected'] if prior else None)
    return prior, evidence, stats


def transact(directory, request=None, previous=None):
    policy.require(directory.is_absolute() and directory.resolve() == directory, '使用无重定向的绝对目录')
    if request is not None:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prior, evidence, stats = walk(directory)
        if request is None:
            return stats
        policy.require(previous == stats['previous'], '并发写入或过期请求')
        row = transition(request, prior, previous)
        if request['outcome'] is not None:
            policy.require(request['outcome']['evidence'] not in evidence, '重复消费证据')
        target = directory / f"{stats['records']:08d}.json"
        with tempfile.NamedTemporaryFile(dir=directory) as f:
            f.write(encode(row) + b'\n')
            f.flush()
            os.fsync(f.fileno())
            os.link(f.name, target)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        response = row['response']
        return dict(head=policy.digest(row), decision=response['decision'],
                    selected=response['selected'], state_digest=response['state_digest'])


def main():
    parser = argparse.ArgumentParser(description='登记或复算本轮选案记录')
    parser.add_argument('command', choices=['append', 'audit'])
    parser.add_argument('directory', type=Path)
    options = parser.parse_args()
    if options.command == 'append':
        obj = decode(sys.stdin.buffer.read())
        policy.require(type(obj) is dict and set(obj) == {'previous', 'request'} and type(obj['request']) is dict,
                       '提交格式无效')
        data = transact(options.directory, obj['request'], obj['previous'])
    else:
        data = transact(options.directory)
    print(encode(data).decode())


if __name__ == '__main__':
    main()
