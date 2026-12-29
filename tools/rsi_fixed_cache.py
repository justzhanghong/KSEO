"""从集群入口的逐请求记录复核 100K 固定业务点。结果仅表示覆盖和完成情况。"""
import argparse
import json
from collections import Counter
from pathlib import Path


LOADS = (261, 351)
CACHE_PERCENT = (0, 80, 95)
INPUT = 100_000
OUTPUT = 768


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def label(value):
    return type(value) is str and bool(value.strip())


def audit_point(point, identity, seen):
    concurrency = point["concurrency"]
    percent = point["target_percent"]
    require(type(concurrency) is int and concurrency in LOADS and
            type(percent) is int and percent in CACHE_PERCENT, "未登记业务点")
    require(point["scope"] == "cluster" and point["gateway"] == identity["gateway"]
            and point["topology"] == identity["topology"] and point["workload"] == identity["workload"]
            and point["artifact"] == identity["artifact"], "入口或试验身份变化")
    require(point["all_caches_reset"] is True and point["warmup_excluded"] is True,
            "缺少清空或预热隔离记录")
    members = set(identity["instances"])
    require(isinstance(point["reset_instances"], list) and len(point["reset_instances"]) == len(members)
            and set(point["reset_instances"]) == members, "缓存未覆盖全部实例")
    rows = point["requests"]
    require(isinstance(rows, list) and len(rows) == 3 * concurrency, "请求规模不符")
    target = INPUT * percent // 100
    tolerance = 1024 if percent else 0
    events = []
    routed = Counter()
    failures = Counter()
    readings = []
    wrong_cache = short_output = 0
    prompts = {}
    for item in rows:
        request = item["id"]
        require(label(request) and request not in seen, "重复请求")
        seen.add(request)
        sample = item["sample"]
        require(label(sample) and sample not in prompts and label(item["input_digest"]), "样本标识")
        prompts[sample] = item["input_digest"]
        require(item["gateway"] == identity["gateway"] and item["instance"] in members, "路由越界")
        routed[item["instance"]] += 1
        require(type(item["input"]) is int and item["input"] == INPUT and
                type(item["output_budget"]) is int and item["output_budget"] == OUTPUT, "输入或输出预算变化")
        begin, end = item["sent_ns"], item["end_ns"]
        require(type(begin) is int and type(end) is int and 0 < begin < end, "请求时间")
        events.extend([(begin, 1), (end, -1)])
        status = item["status"]
        require(label(status), "缺少请求状态")
        if status != "ok":
            failures[status] += 1
            continue
        actual, cached = item["output"], item["cached"]
        require(type(actual) is int and 0 <= actual <= OUTPUT, "输出计数")
        require(type(cached) is int and 0 <= cached <= INPUT, "缓存读数缺失或越界")
        readings.append(cached)
        wrong_cache += abs(cached - target) > tolerance
        short_output += actual != OUTPUT
    require(set(routed) == members, "入口未覆盖全部实例")
    inflight = peak = 0
    # 同时刻先结束旧请求，再计入新请求。
    for _, change in sorted(events):
        inflight += change
        peak = max(peak, inflight)
    require(inflight == 0 and peak == concurrency, "集群并发不符")
    begin_ns = min(events)[0]
    end_ns = max(events)[0]
    errors = sum(failures.values())
    return dict(concurrency=concurrency, target_percent=percent, sent=len(rows),
                first_send_ns=begin_ns, last_end_ns=end_ns, route_counts=dict(routed), peak=peak, failures=dict(failures),
                success_rate=len(readings)/len(rows), cache_outside_band=wrong_cache,
                cache_min=min(readings, default=None), cache_max=max(readings, default=None),
                short_outputs=short_output, complete_outputs=len(readings)-short_output,
                measured_tokens_per_second=(len(readings)-short_output)*OUTPUT*10**9 /
                    (end_ns - begin_ns),
                all_requests_conform=errors == wrong_cache == short_output == 0), prompts


def audit(identity, points):
    for key in ("gateway", "topology", "workload", "artifact", "host", "arm"):
        require(label(identity[key]), "缺少配置标识")
    roster = identity["instances"]
    require(type(roster) is list and roster and all(label(x) for x in roster)
            and len(set(roster)) == len(roster), "实例清单不符")
    cards = identity["cards"]
    require(type(cards) is list and len(cards) == 4 and all(type(c) is int and c >= 0 for c in cards)
            and len(set(cards)) == 4, "每组固定四卡")
    require(isinstance(points, list) and len(points) == 6, "须提供六个业务点")
    rows = {}
    membership = {}
    seen = set()
    for point in points:
        record, samples = audit_point(point, identity, seen)
        tag = (record["concurrency"], record["target_percent"])
        require(tag not in rows, "重复业务点")
        rows[tag] = record
        membership[tag] = samples
    required = {(c, p) for c in LOADS for p in CACHE_PERCENT}
    require(set(rows) == required, "六个固定业务点未覆盖")
    order = sorted(rows.values(), key=lambda r: r["first_send_ns"])
    require(all(a["last_end_ns"] <= b["first_send_ns"] for a, b in zip(order, order[1:])),
            "业务点之间存在未排空的请求")
    return dict(scope="cluster", first_ns=order[0]["first_send_ns"], last_ns=order[-1]["last_end_ns"],
                fixed_points=[rows[k] for k in sorted(rows)],
                submitted=len(seen), all_requests_conform=all(x["all_requests_conform"] for x in rows.values()),
                saturation_verified=False, standard_900s_verified=False, quality_verified=False), membership


def compare(left, right):
    require(left["identity"]["arm"] != right["identity"]["arm"] and
            left["identity"]["host"] == right["identity"]["host"] and
            left["identity"]["workload"] == right["identity"]["workload"]
            and sorted(left["identity"]["cards"]) == sorted(right["identity"]["cards"]), "配对资源或任务变化")
    a, x = audit(left["identity"], left["points"])
    b, y = audit(right["identity"], right["points"])
    require(a["last_ns"] <= b["first_ns"], "两组共用四卡，须按先后顺序运行")
    require(x == y, "跨组提示词或样本集合变化")
    return dict(arms=[a, b], paired_inputs=True, score=None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pair", type=Path)
    data = json.loads(parser.parse_args().pair.read_bytes())
    print(json.dumps(compare(data["left"], data["right"]), ensure_ascii=False, allow_nan=False))
