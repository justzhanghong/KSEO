"""Run extra load levels using the verified 48-lane profile for each length and hit target."""
import argparse
import asyncio

import aiohttp

import fixed
from speed_grid import bracket, validate, gate, next_point
from slo_measure import collect


async def extend(launch):
    if not fixed.FROZEN:
        raise ValueError("Set FROZEN_CASES to the frozen profiles before running")
    original = fixed.OUT
    values = collect(original.parent)
    groups = {}
    for r in values:
        groups.setdefault((round(r["rate"]*100), r["n"]//1024), {})[r["c"]] = r["qualified"]
    # Archived measurements narrow the interval without touching the gateway.
    extra = original / "extra-grid"
    visited = set()
    for (pct, k), observations in groups.items():
        prefix = f"matrix-{k}k-{pct}-c"
        seed = fixed.FROZEN[prefix + "48"][0]
        for path in extra.glob(prefix + "*"):
            c = int(path.name.rsplit("-c", 1)[1])
            if c in observations or path.name != prefix + str(c):
                raise ValueError("duplicate or ambiguous probe")
            observations[c] = gate(validate(path, k*1024, pct, c, seed))
            visited.add(path)
        bracket(observations)
    if visited != set(extra.glob("matrix-*")):
        raise ValueError("unrecognized data directory")
    if not launch:
        for (rate,k), verdicts in groups.items():
            print(k, rate, "bracket", bracket(verdicts), "next", next_point(verdicts))
        return

    fixed.OUT = original / "extra-grid"
    fixed.OUT.mkdir(exist_ok=True)
    try:
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=1024),
                                         timeout=aiohttp.ClientTimeout(total=3600)) as client:
            for (pct,k), observations in groups.items():
                label = f"matrix-{k}k-{pct}-c"
                seed = fixed.FROZEN[label+"48"][0]
                while (c := next_point(observations)) is not None:
                    name = label+str(c)
                    path = fixed.OUT / name
                    if not path.exists():
                        await fixed.point(client, name, k*1024, 256, pct/100, c, replay_seed=seed)
                    observations[c] = gate(validate(path, k*1024, pct, c, seed))
                    print(name, observations[c], flush=True)
                lo, hi = bracket(observations)
                if hi is None or hi != lo + 1:
                    raise RuntimeError(f"{label} inconclusive, expand only with additional capacity")
    finally:
        fixed.OUT = original


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--run", action="store_true", help="Dispatch after the gateway is idle under the suite lock.")
    asyncio.run(extend(parser.parse_args().run))
