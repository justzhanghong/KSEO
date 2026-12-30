"""Recount the two independent Agent Benchmark cohorts from redacted records."""
import json
import re
from pathlib import Path


def check(value, message):
    if not value:
        raise ValueError(message)


def main():
    path = Path(__file__).with_name("results") / "agent-21.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    check(len(rows) == 42, "Expected two cohorts")
    panels = {}
    signatures = set()
    for effort in ("max", "high"):
        cohort = [row for row in rows if row["effort"] == effort]
        check(sorted(row["ordinal"] for row in cohort) == list(range(1, 22)), "Task order")
        plans = {}
        winners = set()
        passed = 0
        for row in cohort:
            i = row["ordinal"]
            check(i not in plans, "Duplicate answer")
            for key in ("record_hash", "verdict_hash", "submission_receipt"):
                digest = row[key]
                check(re.fullmatch("[0-9a-f]{64}", digest) and digest not in signatures, key)
                signatures.add(digest)
            cases = row["counts"]
            groups = [cases] if "total" in cases else [cases["core"], cases["regression"]]
            total, current = 0, 0
            for group in groups:
                check(group.get("skipped", 0) == group.get("errors", 0) == 0, "Evidence gap")
                fails = group.get("failed", group.get("failures", 0))
                check(0 <= fails <= group["total"], "Invalid failure count")
                total += group["total"]
                current += group["total"] - fails
            check(total == row["planned"] and current == row["passed"], "Case mismatch")
            if not row["complete"]:
                check(i == 12 and (total, current) == (7, 0), "Unverified refusal")
            check(row["accepted"] == (row["exit_code"] == 0) == (current == total), "Exit or task mismatch")
            check(row["status"] == ("passed" if row["accepted"] else "failed"), "Verdict mismatch")
            if row["accepted"]:
                winners.add(i)
            plans[i] = total
            passed += current
        check(sum(plans.values()) == 844, "Case denominator")
        panels[effort] = (plans, winners)
        print(f"{effort}  {len(winners)}/21  {passed}/844")
    check(panels["max"][0] == panels["high"][0], "Different task plans")
    print("Both passed", len(panels["max"][1] & panels["high"][1]))


if __name__ == "__main__":
    main()
