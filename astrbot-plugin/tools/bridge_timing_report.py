"""Summarize MineAstr's local debug timings without printing raw log content."""

import argparse
from collections import defaultdict
import math
import re


TIMING = re.compile(
    r"MineAstr timing stage=(?P<stage>[a-z_]+)"
    r"(?: kind=(?P<kind>[a-z_]+))?(?: id=[a-f0-9-]+)?"
    r"(?: outcome=(?P<outcome>[a-z_]+))? elapsed_ms=(?P<ms>\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)(?=\s|$)"
)


def report(lines):
    timings = defaultdict(list)
    for line in lines:
        match = TIMING.search(line)
        if match is not None:
            group = match["stage"], match["kind"] or "-", match["outcome"] or "-"
            value = float(match["ms"])
            if math.isfinite(value):
                timings[group].append(value)
    for (stage, kind, outcome), samples in sorted(timings.items()):
        samples.sort()
        n = len(samples)
        yield stage, kind, outcome, n, samples[math.ceil(n * .50) - 1], samples[math.ceil(n * .95) - 1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", help="AstrBot debug log path")
    args = parser.parse_args()
    with open(args.log, encoding="utf-8", errors="replace") as logs:
        rows = list(report(logs))
    if not rows:
        parser.exit(1, "No MineAstr timing samples found\n")
    print("stage kind outcome n p50_ms p95_ms")
    for stage, kind, outcome, n, p50, p95 in rows:
        print(f"{stage} {kind} {outcome} {n} {p50:.3f} {p95:.3f}")


if __name__ == "__main__":
    main()
