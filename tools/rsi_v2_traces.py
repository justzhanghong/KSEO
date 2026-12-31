"""Record and independently replay the RSI method's decisions. Python 3.10+, Linux.

Only the trusted controller writes this journal. Evidence digests must be resolved
against its separate ledger. The journal alone makes no claim about real gains.
"""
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
                      sort_keys=True, separators=(",", ":")).encode()


def pairs(items):
    result = dict(items)
    policy.require(len(result) == len(items), "字段重复")
    return result


def decode(raw):
    item = json.loads(raw, object_pairs_hook=pairs)
    encode(item)
    return item


def check_sha(value):
    policy.require(isinstance(value, str) and len(value) == 64 and
                   all(c in "0123456789abcdef" for c in value), "摘要无效")
    return value


def implementation():
    paths = [Path(__file__), Path(policy.__file__)]
    return policy.digest({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths})


def transition(request, prior, previous):
    fields = {"parent_service", "remaining", "reserve_seconds", "outcome",
              "actions", "observation", "artifacts", "protocol"}
    policy.require(isinstance(request, dict) and set(request) == fields, "输入合同不符")
    for name in ("parent_service", "observation", "protocol"):
        check_sha(request[name])
    artifacts = request["artifacts"]
    actions = request["actions"]
    policy.require(isinstance(artifacts, dict) and isinstance(actions, list), "候选列表")
    policy.require(len(artifacts) == len(actions), "候选与补丁数不符")
    for action in actions:
        policy.validate(action)
        proof = check_sha(action["patch"])
        policy.require(proof in artifacts and
                       hashlib.sha256(encode(artifacts[proof])).hexdigest() == proof,
                       "补丁内容不匹配")
    prior_state = prior["state"] if prior else None
    if prior:
        policy.require(prior["protocol"] == request["protocol"], "负载合同被替换")
        policy.require(prior_state["pending"] is not None, "决策链已关闭")
    frame = {k: request[k] for k in ("parent_service", "actions", "outcome",
                                      "remaining", "reserve_seconds")}
    frame.update(state=prior_state, prior_digest=prior["state_digest"] if prior else None)
    result = policy.step(frame)
    choice = result["state"]["pending"]
    selected = None
    if choice:
        selected = dict(patch=choice["action"]["patch"], receipt=choice["receipt"],
                        parent_service=request["parent_service"], probe=choice["action"]["probe"])
    report = dict(previous=previous, protocol=request["protocol"], selected=selected,
                  observation=request["observation"], **result)
    record = dict(implementation=implementation(), request=request, response=report)
    return record


def walk(directory):
    prior = None
    previous = None
    revisions = changes = measured_changes = reversions = 0
    evidence = set()
    seq = 0
    for path in sorted(directory.glob("*.json")):
        policy.require(path.name == f"{seq:08d}.json" and path.is_file()
                       and not path.is_symlink(), "序号缺失或路径重定向")
        row = decode(path.read_bytes())
        req = row["request"]
        expected = transition(req, prior, previous)
        policy.require(encode(expected) == encode(row), "记录与重放不一致")
        outcome = req["outcome"]
        if outcome is not None:
            policy.require(outcome["evidence"] not in evidence, "重复消费证据")
            evidence.add(outcome["evidence"])
            before = prior["decision"]
            if (before["changed"] and before["update"]["kind"] == "revise"
                    and not prior["selected"]["probe"] and outcome["passed"]
                    and outcome["cause"] == "success"):
                measured_changes += 1
        previous = policy.digest(row)
        prior = row["response"]
        decision = prior["decision"]
        revisions += decision["update"]["kind"] == "revise"
        reversions += decision["update"]["kind"] == "rollback"
        changes += decision["changed"]
        seq += 1
    stats = dict(records=seq, revisions=revisions, reversions=reversions,
                 changed=changes, changed_with_pass_receipt=measured_changes,
                 previous=previous, pending=prior["selected"] if prior else None)
    return prior, evidence, stats


def transact(directory, request=None, previous=None):
    policy.require(directory.is_absolute() and directory.resolve() == directory,
                   "使用无重定向的绝对目录")
    if request is not None:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prior, evidence, stats = walk(directory)
        if request is None:
            return stats
        policy.require(previous == stats["previous"], "并发写入或过期请求")
        row = transition(request, prior, previous)
        if request["outcome"] is not None:
            policy.require(request["outcome"]["evidence"] not in evidence, "重复消费证据")
        target = directory / f"{stats['records']:08d}.json"
        with tempfile.NamedTemporaryFile(dir=directory) as f:
            f.write(encode(row) + b"\n")
            f.flush()
            os.fsync(f.fileno())
            os.link(f.name, target)
        response = row["response"]
        return dict(head=policy.digest(row), decision=response["decision"],
                    selected=response["selected"], state_digest=response["state_digest"])


def main():
    parser = argparse.ArgumentParser(description="按本轮自己的证据登记或复算选案记录")
    parser.add_argument("command", choices=["append", "audit"])
    parser.add_argument("directory", type=Path)
    options = parser.parse_args()
    if options.command == "append":
        obj = decode(sys.stdin.buffer.read())
        policy.require(set(obj) == {"previous", "request"} and isinstance(obj["request"], dict),
                       "提交格式无效")
        data = transact(options.directory, obj["request"], obj["previous"])
    else:
        data = transact(options.directory)
    print(encode(data).decode())


if __name__ == "__main__":
    main()
