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


PROBES = (64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384)


def bracket(observed):
    """Return 0 when no positive concurrency has passed and None if no higher load has failed."""
    if not observed or any(type(c) is not int or c < 1 or type(ok) is not bool
                           for c, ok in observed.items()):
        raise ValueError("Expected integer loads with boolean outcomes")
    lower = max((c for c, ok in observed.items() if ok), default=0)
    failed = [c for c, ok in observed.items() if not ok]
    if any(c < lower for c in failed):
        raise ValueError("Nonmonotone SLO curve. Retain the conflicting points for review.")
    return lower, min(failed, default=None)


def next_point(observed):
    """Expand first if needed. Never declare a missing upper bound a saturation point."""
    lo, hi = bracket(observed)
    if hi is None:
        return next((c for c in PROBES if c > lo), None)
    if hi == lo + 1:
        return None
    return (hi + lo) // 2
