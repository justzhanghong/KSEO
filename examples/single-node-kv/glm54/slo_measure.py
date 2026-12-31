"""Verify requests and release the base sweep separately from extra probes."""
import argparse
import json
from pathlib import Path

from audit_matrix import SHAPES, check, summarize
from speed_grid import bracket, validate


def collect(root, expanded=False):
    rows = []
    grades = {}
    for rate, size, c in SHAPES:
        name = f"matrix-{size}k-{rate}-c{c}"
        point = root/"results"/name
        profile = json.loads((root/"original"/name/"case.json").read_text())
        check(profile == json.loads((point/"case.json").read_text()), f"seed {name}")
        result = summarize(point, rate, size, c)
        result.update(source="matrix", profile=name)
        grades.setdefault((rate,size),{})[c] = result["qualified"]
        rows.append(result)
    check(len(rows)==147 and sum(r["count"]for r in rows)==6993, "replay volume")
    if expanded:
        extra = root / "results" / "extra-grid"
        for (rate, size), points in grades.items():
            prefix = f"matrix-{size}k-{rate}-c"
            seed = json.loads((root/"original"/(prefix+"48")/"case.json").read_text())[0]
            # Replay all archived probes, including historical coarse observations.
            for folder in sorted(extra.glob(prefix+"*")):
                c = int(folder.name[len(prefix):])
                check(c > 0 and c not in points and folder.name == prefix+str(c), "ambiguous load")
                name = prefix+str(c)
                path = extra / name
                validate(path, size*1024, rate, c, seed)
                row = summarize(path, rate, size, c)
                row.update(source="supplement", profile=name)
                points[c] = row["qualified"]
                rows.append(row)
            lo, hi = bracket(points)
            check(hi == lo + 1, f"{prefix} not bracketed at single concurrency")
        check(len(rows)-147 == len(list(extra.glob('matrix-*'))), "unexpected or unfinished supplement")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--expanded", action="store_true")
    parser.add_argument("--destination",type=Path,required=True)
    options=parser.parse_args()
    records = collect(options.workspace, options.expanded)
    with options.destination.open("x") as f:
        json.dump(records, f, allow_nan=False, separators=(",", ":"))
    print(len(records), sum(r["success"] for r in records))
