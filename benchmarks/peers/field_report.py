"""Validate a complete field comparison and write per-engine trial medians."""

import csv
import hashlib
import json
import math
import sys
from collections import defaultdict
from itertools import product

import fields
import run


def require(condition, message):
    if not condition:
        raise ValueError(message)


def summarize(rows):
    rows = iter(rows)
    env = next(rows)
    require(env["kind"] == "environment" and type(env["smoke"]) is bool, "invalid environment")
    smoke = env["smoke"]
    policies = (1,) if smoke else (1, 32, 128)
    sizes = (1024,) if smoke else (1024, 1 << 20)
    trials = 1 if smoke else 3
    remaining = set(product(policies, fields.ENGINES))
    groups = defaultdict(dict)
    for row in rows:
        rules, engine = row["rules"], row["engine"]
        if row["kind"] == "controls":
            require((rules, engine) in remaining, "unexpected controls")
            remaining.remove((rules, engine))
            cases = fields.controls(rules)
            expected = run.score(cases, [c.deny for c in cases])
            require(all(row[k] == v for k, v in expected.items()), "incorrect controls")
            continue
        require(row["kind"] == "timing", "unexpected record")
        key = rules, row["bytes"], row["workload"], row["workers"], engine
        require(row["repeat"] not in groups[key], "duplicate sample")
        require(all(math.isfinite(row[k]) and row[k] >= 0 for k in run.METRICS), "invalid metric")
        require(row["ops_s"] > 0 and row["peak_rss_mib"] > 0, "missing throughput or RSS")
        require(row["p50_us"] <= row["p95_us"] <= row["p99_us"], "invalid percentiles")
        groups[key][row["repeat"]] = row
    require(not remaining, "missing controls")
    result = []
    for rules, size, workload in product(policies, sizes, fields.WORKLOADS):
        text, matches = fields.payload(size, rules, workload)
        digest = hashlib.sha256(text.encode()).hexdigest()
        scans = 8 if smoke else (4096 if size == 1024 else 128)
        for workers, engine in product((1, 4), fields.ENGINES):
            samples = groups.pop((rules, size, workload, workers, engine), {})
            require(set(samples) == set(range(trials)), "missing trial")
            for row in samples.values():
                require(row["sha256"] == digest and row["matches"] == matches, "wrong input")
                require(row["scans"] == scans, "incomplete trial")
            result.append({"rules": rules, "bytes": size, "workload": workload, "workers": workers,
                           "engine": engine, **run.summary(samples.values())})
    require(not groups, "unexpected trials")
    return result


if __name__ == "__main__":
    report = summarize(json.loads(line) for line in sys.stdin)
    writer = csv.DictWriter(sys.stdout, fieldnames=list(report[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(report)
