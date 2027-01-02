"""只读重放选案，分开计数反馈、严格改选、回退归因和实测结果。"""
import argparse
from collections import Counter
import fcntl
import json
from pathlib import Path

if __package__:
    from . import rsi_v2_traces as traces
else:
    import rsi_v2_traces as traces


def category(old, new, options):
    if not options:
        return "empty_stop"
    if old is None and new is None:
        return "unaffordable"
    if new is None:
        return "lost_dispatch"
    if old is None:
        return "new_dispatch"
    return "same" if old == new else "strict_switch"


def result_type(selected, feedback):
    if not selected:
        return "no_dispatch"
    prefix = "probe" if selected["probe"] else "formal"
    if not feedback:
        status = "unresolved"
    elif not feedback["passed"]:
        status = feedback["cause"]
    else:
        status = "positive" if feedback["gain"] > 0 else "nonpositive"
    return prefix + "_" + status


def inspect(directory, head):
    """只接受独立保存的预期链头。先重放，后读取整条链。"""
    traces.check_sha(head)
    if not directory.is_absolute() or directory.resolve() != directory:
        raise ValueError("请提供无重定向的绝对目录")
    file = directory / ".lock"
    if file.is_symlink() or not file.is_file():
        raise ValueError("缺少原始锁文件")
    with file.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        _, _, audit = traces.walk(directory)
        if audit["previous"] != head:
            raise ValueError("链头不匹配")
        rows = [traces.decode((directory / f"{i:08d}.json").read_bytes())
                for i in range(audit["records"])]
        cursor = None
        for row in rows:
            if row["response"]["previous"] != cursor:
                raise ValueError("记录发生变化")
            cursor = traces.policy.digest(row)
        if cursor != head:
            raise ValueError("记录在重放后发生变化")
    return summarize(rows, head)


def summarize(rows, head):
    decisions, results, details = Counter(), Counter(), []
    for idx, row in enumerate(rows):
        d = row["response"]["decision"]
        selected = row["response"]["selected"]
        outcome = rows[idx + 1]["request"]["outcome"] if idx + 1 < len(rows) else None
        old, new, fixed = [d[k]["chosen"] for k in ("before", "after", "fixed")]
        kind = category(old, new, row["request"]["actions"])
        changed = kind == "strict_switch"
        transition = d["update"]["kind"]
        key = d["influence"]
        pivotal = [trial for trial, other in d["ablations"].items() if other != new]
        metric = result_type(selected, outcome)
        before, after = [d[k]["scores"] for k in ("before", "after")]
        comparison = [(a, b) for a, b in zip(before, after)]
        if len(before) != len(after) or any(a["id"] != b["id"] for a, b in comparison):
            raise ValueError("同轮候选未对齐")
        decisions[kind] += 1
        results[metric] += 1
        details.append(dict(
            round=idx + 1, operation=transition, category=kind,
            rules_changed=d["previous"] != d["active"],
            rate_changes=sum(a["rate"] != b["rate"] for a, b in comparison),
            cost_changes=sum(a["cost"] != b["cost"] for a, b in comparison),
            excluded=sum(not r["fits"] for r in after),
            before=old, after=new, fixed=fixed, differs_from_fixed=new != fixed,
            inherited_difference=old == new and new != fixed,
            switch_on_insert=changed and transition == "revise",
            switch_on_rollback=changed and transition == "rollback",
            sole_pivotal=pivotal[0] if len(pivotal) == 1 else None,
            attributed=key,
            penalty_evaluated=key is not None and outcome is not None and outcome["cause"] != "external",
            result=metric,
            formal_switch_passed=changed and metric in ("formal_positive", "formal_nonpositive"),
            formal_switch_positive=changed and metric == "formal_positive"))
    fields = ("rules_changed", "rate_changes", "cost_changes", "excluded",
              "differs_from_fixed", "inherited_difference", "switch_on_insert",
              "switch_on_rollback", "penalty_evaluated", "formal_switch_passed",
              "formal_switch_positive")
    return dict(head=head, records=len(rows), decisions=dict(decisions), results=dict(results),
                totals={k: sum(x[k] for x in details) for k in fields}, details=details)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="按已登记链头重放并分类，输出 JSON")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--head", required=True)
    args = parser.parse_args()
    print(json.dumps(inspect(args.directory, args.head), sort_keys=True, allow_nan=False))
