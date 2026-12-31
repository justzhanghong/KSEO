"""KSEO-RSI v2. Rank operator proposals and replay measured prediction errors.

Run python3 tools/rsi_v2_policy.py < decision.json. The controller retains the
input, returned receipt, and updated state. No clock, service or judge access.
"""
import copy
import hashlib
import json
import math
import sys


def digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def initial():
    return {"rules": {}, "fallback": {}, "seen": [], "errors": {}, "history": {},
            "visited": [], "penalties": {}, "pending": None, "remaining": 43200}


def scope(parent, action):
    return digest([parent, action["family"], action["probe"]])


def validate(action):
    fields = {"id", "family", "gain", "probability", "seconds", "probe", "refute", "patch"}
    require(isinstance(action, dict) and set(action) == fields, "候选字段不完整或未登记")
    for key in ("id", "family", "refute", "patch"):
        require(isinstance(action[key], str) and action[key].strip(), key)
    for key in ("gain", "probability", "seconds"):
        require(number(action[key]), key)
    require(0 <= action["probability"] <= 1 and action["seconds"] > 0, "概率或耗时无效")
    require(type(action["probe"]) is bool, "探测标记必须为布尔值")


def expected(a):
    return max(0, a["gain"]) * a["probability"]


def rank(actions, rules, remaining, explore, visited, parent, reserve):
    rows = []
    for a in actions:
        key = scope(parent, a)
        correction = rules.get(key, {})
        minimum = 0 if a["probe"] else 900 + reserve
        seconds = max(a["seconds"], minimum, correction.get("tail", 0))
        rate = expected(a) * correction.get("discount", 1) / seconds
        rows.append({"id": a["id"], "cost": seconds, "rate": rate,
                     "fits": seconds <= remaining,
                     "probe": a["probe"] and key not in visited and seconds < 900})
    allowed = [row for row in rows if row["fits"]]
    probes = [row for row in allowed if row["probe"]]
    if explore and probes:
        best = min(probes, key=lambda row: (row["cost"], -row["rate"], row["id"]))
    else:
        best = min(allowed, key=lambda row: (-row["rate"], row["id"]), default=None)
    return {"chosen": best["id"] if best else None, "scores": rows}


def restore(rules, key, old):
    if old is None:
        rules.pop(key, None)
    else:
        rules[key] = copy.deepcopy(old)


def learn(state, outcome):
    pending = state["pending"]
    if pending is None:
        require(outcome is None, "没有对应的已派发动作")
        return {"kind": "initial"}
    require(isinstance(outcome, dict) and set(outcome) == {
        "receipt", "trial", "passed", "gain", "seconds", "cause", "patch",
        "parent_service", "evidence"
    }, "反馈合同不符")
    require(outcome["receipt"] == pending["receipt"], "反馈与决策不符")
    action = pending["action"]
    parent = pending["parent_service"]
    require(parent == outcome["parent_service"], "父服务不符")
    require(action["patch"] == outcome["patch"], "实际补丁与决策不符")
    evidence = outcome["evidence"]
    require(isinstance(evidence, str) and len(evidence) == 64 and
            all(x in "0123456789abcdef" for x in evidence), "缺少证据摘要")
    trial = outcome["trial"]
    require(isinstance(trial, str) and trial and trial not in state["seen"], "试验重复")
    require(number(outcome["seconds"]) and outcome["seconds"] > 0, "耗时无效")
    require(type(outcome["passed"]) is bool, "缺少验收结果")
    require(outcome["cause"] in ("service", "external", "success"), "归因无效")
    if outcome["passed"]:
        require(outcome["cause"] == "success" and number(outcome["gain"]), "收益无效")
        require(action["probe"] or outcome["seconds"] >= 900, "正式计分窗不完整")
    else:
        require(outcome["cause"] != "success" and outcome["gain"] is None, "失败不能记作收益")
    state["seen"].append(trial)
    state["pending"] = None
    if outcome["cause"] == "external":
        return {"kind": "excluded", "trial": trial}

    key = scope(parent, action)
    if key not in state["visited"]:
        state["visited"].append(key)
    gain = outcome["gain"] if outcome["passed"] else 0
    elapsed = outcome["seconds"]
    predicted = expected(action)
    sample = dict(trial=trial, actual=gain, seconds=elapsed, predicted=predicted,
                  budget=pending["budget"], parent=parent, patch=action["patch"],
                  family=action["family"], probe=action["probe"], evidence=evidence,
                  passed=outcome["passed"], receipt=pending["receipt"])
    history = state["history"].setdefault(key, [])
    history.append(sample)

    # Attribute a divergence only if undoing one specific amendment changes the decision.
    blame = pending["influence"]
    if blame is not None:
        count = state["penalties"][blame] + 1 if gain <= 0 else 0
        state["penalties"][blame] = count
        if count >= 2:
            removed = state["rules"][blame]
            restore(state["rules"], blame, state["fallback"].pop(blame))
            del state["penalties"][blame]
            state["errors"][blame] = []
            return {"kind": "rollback", "trial": trial, "scope": blame, "removed": removed}

    misses = state["errors"].setdefault(key, [])
    if gain < predicted or elapsed > sample["budget"] or not outcome["passed"]:
        misses.append(trial)
    window = history[-8:]
    recent = {r["trial"] for r in window}
    misses[:] = [m for m in misses if m in recent]
    if len(misses) < 2:
        return {"kind": "observe", "trial": trial}

    # With at most eight observations the nearest-rank P90 is the maximum.
    tail = max(item["seconds"] for item in window)
    forecast = sum(item["predicted"] for item in window)
    actual = sum(max(0, item["actual"]) for item in window)
    factor = min(1.0, (1 + actual) / (1 + forecast))
    new_rule = {"tail": tail, "discount": factor}
    support = list(misses)
    misses.clear()
    old = state["rules"].get(key)
    if new_rule == old:
        return {"kind": "unchanged", "evidence": support}
    state["fallback"][key] = old
    state["penalties"][key] = 0
    state["rules"][key] = new_rule
    return {"kind": "revise", "scope": key, "family": action["family"], "evidence": support,
            "rule": new_rule, "parent_rule": old, "refute": action["refute"]}


def step(frame):
    require(set(frame) == {"state", "outcome", "actions", "remaining", "parent_service",
                            "reserve_seconds", "prior_digest"}, "输入字段不匹配")
    require(frame["prior_digest"] == (None if frame["state"] is None else digest(frame["state"])),
            "与上次登记的状态摘要不符")
    state = initial() if frame["state"] is None else copy.deepcopy(frame["state"])
    require(isinstance(state, dict) and set(state) == set(initial()), "状态字段不匹配")
    parent = frame["parent_service"]
    require(isinstance(parent, str) and parent.strip(), "需要父服务")
    actions, remaining = frame["actions"], frame["remaining"]
    reserve = frame["reserve_seconds"]
    require(number(reserve) and reserve > 0, "需要部署、预热、验收与封存的时间估计")
    require(number(remaining) and 0 <= remaining <= state["remaining"] <= 43200, "剩余时间无效")
    require(isinstance(actions, list), "候选列表")
    for action in actions:
        validate(action)
    require(len({a["id"] for a in actions}) == len(actions), "候选 ID 重复")
    previous = copy.deepcopy(state["rules"])
    update = learn(state, frame["outcome"])
    state["remaining"] = remaining
    explore = (len(state["seen"]) + 1) % 4 == 0
    args = (remaining, explore, state["visited"], parent, reserve)
    old = rank(actions, previous, *args)
    new = rank(actions, state["rules"], *args)
    fixed = rank(actions, {}, *args)
    pivotal = []
    for key, backup in sorted(state["fallback"].items()):
        revert = dict(state["rules"])
        restore(revert, key, backup)
        if rank(actions, revert, *args)["chosen"] != new["chosen"]:
            pivotal.append(key)
    influence = pivotal[0] if len(pivotal) == 1 else None
    decision = {"service": parent, "input": digest(frame),
                "previous": digest(previous), "active": digest(state["rules"]),
                "update": update, "before": old, "after": new, "fixed": fixed,
                "changed": old["chosen"] != new["chosen"], "exploration_slot": explore,
                "influence": influence}
    decision["receipt"] = digest(decision)
    if new["chosen"] is not None:
        selected = next(a for a in actions if a["id"] == new["chosen"])
        row = next(r for r in new["scores"] if r["id"] == new["chosen"])
        state["pending"] = {"receipt": decision["receipt"], "action": copy.deepcopy(selected),
                            "parent_service": parent, "influence": influence, "budget": row["cost"]}
    return {"decision": decision, "state": state, "state_digest": digest(state)}


if __name__ == "__main__":
    print(json.dumps(step(json.load(sys.stdin)), ensure_ascii=False, allow_nan=False))
