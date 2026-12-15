#!/usr/bin/env python3
"""用冻结合同和实际采样原件独立复核 1214 简版技术验收。"""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from audit_raw import audit_performance, audit_replay


def load(path):
    return json.loads(path.read_text())


def candidate_identity(path, model):
    content = path.read_bytes()
    manifest = json.loads(content)
    if manifest["model"] != model:
        raise ValueError(f"证据的模型与冻结合同不符: {path}")
    return {key: manifest[key] for key in ("id", "model", "engine_image_id", "frontend_image_id")} | {
        "frontend_core_sha256": manifest.get("frontend_core_sha256"),
        "manifest_sha256": sha256(content).hexdigest(),
    }


def review_evidence(root, review, cases):
    results = {}
    for case in cases:
        record = review.get(case, {})
        if not {"path", "sha256", "candidate", "status"} <= record.keys():
            results[case] = "evidence_missing"
            continue
        evidence = (root / record["path"]).resolve()
        if not evidence.is_relative_to(root) or not evidence.is_file() or not record["candidate"]:
            results[case] = "evidence_invalid"
        elif sha256(evidence.read_bytes()).hexdigest() != record["sha256"]:
            results[case] = "checksum_mismatch"
        else:
            results[case] = record["status"]
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--performance", required=True, type=Path,
                        help="包含 c104/、c140/ 的正式采样目录")
    parser.add_argument("--replay", required=True, type=Path, help="三小时回放的 run/ 目录")
    parser.add_argument("--source", required=True, type=Path, help="冻结的匿名源画像")
    parser.add_argument("--evidence-root", required=True, type=Path)
    parser.add_argument("--review", required=True, type=Path, help="独立审核人冻结的逐项证据清单")
    args = parser.parse_args()

    contract = load(args.contract)
    if contract["schema"] != "deepseek_v41_flash_1214_b300_day0_v1":
        parser.error("需要 1214 B300 简版业务合同")
    task = args.contract.resolve().parent.parent
    limits = load(task / contract["performance_contract"])
    target = limits["target_token_weighted_cache_hit_ratio"]
    cache_tolerance = 512 / limits["input_tokens"]
    performance = {}
    for concurrency in limits["required_concurrencies_in_order"]:
        directory = args.performance / f"c{concurrency}"
        if load(directory / "summary.json")["contract"] != limits:
            parser.error(f"C{concurrency} 实测合同与冻结版本不同")
        result = audit_performance(directory)
        passed = (result["concurrency"] == concurrency
                  and result["success_ratio"] >= limits["minimum_success_ratio"]
                  and result["mean_ttft_s"] is not None and result["mean_ttft_s"] <= limits["mean_ttft_limit_seconds"]
                  and result["mean_tpot_s"] is not None and result["mean_tpot_s"] <= limits["mean_tpot_limit_seconds"]
                  and result["actual_cache_ratio"] is not None
                  and abs(result["actual_cache_ratio"] - target) <= cache_tolerance
                  and result["both_workers_generated"] and result["both_workers_dspark_activity"])
        performance[f"C{concurrency}"] = {"passed": passed, "audit": result}

    replay_limits = contract["replay"]
    replay_window = load(args.replay / "contract.json")
    if (replay_window["duration_seconds"] != replay_limits["duration_seconds"]
            or replay_window["concurrency_cap"] != replay_limits["concurrency"]
            or replay_window["closed_loop"] is not True):
        parser.error("回放的时间、并发或调度与冻结合同不同")
    replay = audit_replay(args.replay, args.source)
    success = replay["status_counts"].get("success", 0) / replay["rows"] if replay["rows"] else 0
    replay_passed = (replay["all_accounted_for"] and replay["containers_stable"]
                     and replay["peak_requests_on_wire"] == replay_limits["concurrency"]
                     and replay["per_request_maximum_sse_gap_s"] is not None
                     and replay["per_request_maximum_sse_gap_s"]["max"] <= replay_limits["maximum_output_gap_seconds"]
                     and len(replay["dispatched_by_hour"]) == 3
                     and not replay["scheduler_errors"]
                     and success >= replay_limits["minimum_success_ratio"])
    review = load(args.review)
    cases = review_evidence(args.evidence_root.resolve(), review["cases"], contract["required_review_cases"])
    technical_passed = all(point["passed"] for point in performance.values()) and replay_passed and all(
        status == "passed" for status in cases.values()
    )
    print(json.dumps({
        "technical_status": "passed" if technical_passed else "not_passed",
        "platform_approval": review.get("platform_approval", "pending"),
        "candidates": {
            "performance": candidate_identity(args.performance / "manifest.json", contract["model"]),
            "replay": candidate_identity(args.replay.parent / "manifest.json", contract["model"]),
        },
        "performance": performance, "replay": {"passed": replay_passed, "success_ratio": success, "audit": replay},
        "reviewed_cases": cases, "deferred": contract["deferred"],
    }, ensure_ascii=False, indent=2))
    raise SystemExit(0 if technical_passed else 1)


if __name__ == "__main__":
    main()
