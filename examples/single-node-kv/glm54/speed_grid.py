"""Consolidate the 147-point sweep and select additional concurrency brackets."""
import json
import math
from pathlib import Path


def read(path):
    return json.loads(path.read_text())


def gate(s):
    return s["ttft"] <= 10 and s["tpot"] <= 50


def validate(folder, n, rate, c, seed):
    summary = read(folder / "summary.json")
    shape = read(folder / "case.json")
    if shape != [seed, n, 256, rate/100, c, 0]:
        raise ValueError(f"{folder.name} shape")
    if not (summary["success"] == summary["count"] == c * 3):
        raise ValueError(f"{folder.name} request failure")
    if not all(math.isfinite(summary[k]) and summary[k] >= 0 for k in ["ttft", "tpot", "hit"]):
        raise ValueError("invalid measurements")
    if abs(summary["hit"] - rate/100) > max(.005, 256/n):
        raise ValueError(f"{folder.name} cache miss outside tolerance")
    if summary["passed"] != gate(summary):
        raise ValueError(f"{folder.name} mean gate")
    return summary


def next_point(observed):
    # All seven initial points are measured even if an earlier one exceeded the SLO.
    passed = [c for c, good in observed.items() if good]
    if not passed:
        return None
    lo = max(passed)
    exceeded = [c for c, good in observed.items() if not good and c > lo]
    if not exceeded:
        return next((v for v in (64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384) if v > lo), None)
    hi = min(exceeded)
    stride = 1 if hi <= 8 else 4
    if hi - lo <= stride:
        return None
    mid = (lo+hi)//(2*stride)*stride
    return mid if lo < mid < hi else None
