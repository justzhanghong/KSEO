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
    return {"rules": {}, "fallback": None, "seen": [], "errors": {},
            "history": {}, "visited": [], "penalties": 0, "pending": None}


def validate(action):
    fields = {"id", "family", "gain", "probability", "seconds", "probe", "refute", "patch"}
    require(set(action) == fields, "候选字段不完整或未登记")
    for key in ("id", "family", "refute", "patch"):
        require(isinstance(action[key], str) and action[key].strip(), key)
    for key in ("gain", "probability", "seconds"):
        require(number(action[key]), key)
    require(0 <= action["probability"] <= 1 and action["seconds"] > 0, "概率或耗时无效")
    require(type(action["probe"]) is bool, "探测标记必须为布尔值")


def rank(actions, rules, remaining, explore, visited):
    rows = []
    for action in actions:
        family = action["family"]
        correction = rules.get(family, {})
        seconds = max(action["seconds"], correction.get("tail", 0))
        expected = max(0, action["gain"]) * action["probability"]
        rate = expected * correction.get("discount", 1) / seconds
        rows.append({"id": action["id"], "cost": seconds, "rate": rate,
                     "fits": seconds <= remaining,
                     "probe": action["probe"] and family not in visited})
    allowed = [row for row in rows if row["fits"]]
    probes = [row for row in allowed if row["probe"]]
    if explore and probes:
        best = min(probes, key=lambda row: (row["cost"], -row["rate"], row["id"]))
    else:
        best = min(allowed, key=lambda row: (-row["rate"], row["id"]), default=None)
    return {"chosen": best["id"] if best else None, "scores": rows}


def learn(state, outcome):
    pending = state["pending"]
    if pending is None:
        require(outcome is None, "没有对应的已派发动作")
        return {"kind": "initial"}
    require(isinstance(outcome, dict) and set(outcome) == {
        "receipt", "trial", "passed", "gain", "seconds", "cause", "patch"
    }, "反馈合同不符")
    require(outcome["receipt"] == pending["receipt"], "反馈与决策不符")
    action = pending["action"]
    require(action["patch"] == outcome["patch"], "实际补丁与决策不符")
    trial = outcome["trial"]
    require(isinstance(trial, str) and trial and trial not in state["seen"], "试验重复")
    require(number(outcome["seconds"]) and outcome["seconds"] > 0, "耗时无效")
    require(type(outcome["passed"]) is bool, "缺少验收结果")
    require(outcome["cause"] in ("service", "external", "success"), "归因无效")
    if outcome["passed"]:
        require(outcome["cause"] == "success" and number(outcome["gain"]), "收益无效")
    else:
        require(outcome["cause"] != "success" and outcome["gain"] is None, "失败不能记作收益")
    state["seen"].append(trial)
    state["pending"] = None
    if outcome["cause"] == "external":
        return {"kind": "excluded", "trial": trial}

    family = action["family"]
    if family not in state["visited"]:
        state["visited"].append(family)
    gain = outcome["gain"] if outcome["passed"] else 0
    elapsed = outcome["seconds"]
    sample = {"trial": trial, "actual": gain, "seconds": elapsed,
              "predicted": action["gain"], "budget": action["seconds"]}
    history = state["history"].setdefault(family, [])
    history.append(sample)
    if pending["changed"] and gain <= 0 and state["fallback"] is not None:
        state["penalties"] += 1
        if state["penalties"] >= 2:
            state["rules"] = state["fallback"]
            state["fallback"] = None
            state["penalties"] = 0
            state["errors"] = {}
            return {"kind": "rollback", "trial": trial}
    misses = state["errors"].setdefault(family, [])
    if gain < action["gain"] or elapsed > action["seconds"] or not outcome["passed"]:
        misses.append(trial)
    if len(misses) < 2:
        return {"kind": "observe", "trial": trial}

    window = history[-8:]
    durations = sorted(item["seconds"] for item in window)
    tail = durations[math.ceil(0.9 * len(durations)) - 1]
    expected = sum(max(0, item["predicted"]) for item in window)
    realized = sum(max(0, item["actual"]) for item in window)
    factor = min(1.0, (1 + realized) / (1 + expected))
    new_rule = {"tail": tail, "discount": factor}
    evidence = list(misses)
    misses.clear()
    if new_rule == state["rules"].get(family):
        return {"kind": "unchanged", "evidence": evidence}
    if state["fallback"] is None:
        state["fallback"] = copy.deepcopy(state["rules"])
    state["rules"][family] = new_rule
    return {"kind": "revise", "family": family, "evidence": evidence,
            "rule": new_rule, "refute": action["refute"]}


def step(frame):
    require(set(frame) == {"state", "outcome", "actions", "remaining", "parent_service"},
            "仅接收本轮状态、反馈、候选、剩余时间和父服务")
    state = initial() if frame["state"] is None else copy.deepcopy(frame["state"])
    require(set(state) == set(initial()), "状态字段不匹配")
    require(isinstance(frame["parent_service"], str) and frame["parent_service"], "需要父服务")
    actions, remaining = frame["actions"], frame["remaining"]
    require(number(remaining) and 0 <= remaining <= 43200, "剩余时间无效")
    for action in actions:
        validate(action)
    require(len({a["id"] for a in actions}) == len(actions), "候选 ID 重复")
    previous = copy.deepcopy(state["rules"])
    update = learn(state, frame["outcome"])
    explore = (len(state["seen"]) + 1) % 4 == 0
    args = (remaining, explore, state["visited"])
    old = rank(actions, previous, *args)
    new = rank(actions, state["rules"], *args)
    fixed = rank(actions, {}, *args)
    decision = {"service": frame["parent_service"], "input": digest(frame),
                "previous": digest(previous), "active": digest(state["rules"]),
                "update": update, "before": old, "after": new, "fixed": fixed,
                "changed": old["chosen"] != new["chosen"], "exploration_slot": explore}
    decision["receipt"] = digest(decision)
    if new["chosen"] is not None:
        selected = next(a for a in actions if a["id"] == new["chosen"])
        state["pending"] = {"receipt": decision["receipt"], "action": copy.deepcopy(selected),
                            "changed": fixed["chosen"] != new["chosen"]}
    return {"decision": decision, "state": state}


if __name__ == "__main__":
    print(json.dumps(step(json.load(sys.stdin)), ensure_ascii=False, allow_nan=False))
