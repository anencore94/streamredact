"""Validate a complete field comparison and write per-engine trial medians."""

import argparse
import csv
import hashlib
import json
import math
import sys
from collections import defaultdict
from itertools import product

import corpus
import fields
import run


def require(condition, message):
    if not condition:
        raise ValueError(message)


def summarize(rows):
    rows = iter(rows)
    env = next(rows, {})
    require(isinstance(env, dict) and env.get("kind") == "environment"
            and type(env.get("smoke")) is bool, "invalid environment")
    require(env.get("corpus_sha256") == corpus.fingerprint(), "control corpus mismatch")
    smoke = env["smoke"]
    policies = (1,) if smoke else (1, 32, 128)
    sizes = (1024,) if smoke else (1024, 1 << 20)
    trials = 1 if smoke else 3
    remaining = set(product(policies, fields.ENGINES))
    groups = defaultdict(dict)
    for row in rows:
        rules, engine = row["rules"], row["engine"]
        require(type(rules) is int and rules in policies and engine in fields.ENGINES, "unknown profile")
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
        require(all(type(row[k]) is int for k in ("repeat", "workers", "scans", "bytes", "matches")),
                "invalid trial counts")
        require(all(type(row[k]) in (float, int) and math.isfinite(row[k]) and row[k] >= 0
                    for k in run.METRICS), "invalid metric")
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


def comparison(report):
    """Compare only like-for-like cells. Each condition contributes one vote."""
    groups = defaultdict(dict)
    for row in report:
        key = row["rules"], row["bytes"], row["workers"], row["workload"]
        require(row["engine"] not in groups[key], "duplicate engine")
        groups[key][row["engine"]] = row
    require(len(groups) == 60, "comparisons require the full matrix")
    require(all(set(group) == set(fields.ENGINES) for group in groups.values()), "missing engine")
    for peer in ("siphon", "regex_set"):
        for size in (1024, 1 << 20, None):
            subset = [group for key, group in groups.items() if size is None or key[1] == size]
            for metric in run.METRICS:
                pairs = [(group["stream"][metric], group[peer][metric]) for group in subset]
                yield (peer, size, metric, sum(a < b for a, b in pairs),
                       sum(a == b for a, b in pairs), sum(a > b for a, b in pairs))


def markdown(report):
    lines = ["| Peer | Bytes | Metric | Lower | Equal | Higher |",
             "| --- | ---: | --- | ---: | ---: | ---: |"]
    for peer, size, metric, lower, equal, higher in comparison(report):
        lines.append(f"| {peer} | {size or 'all'} | {metric} | {lower} | {equal} | {higher} |")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--markdown", action="store_true",
                        help="Count lower, equal and higher StreamRedact values by peer and field size")
    options = parser.parse_args()
    report = summarize(json.loads(line) for line in sys.stdin)
    if options.markdown:
        print(markdown(report))
    else:
        writer = csv.DictWriter(sys.stdout, fieldnames=list(report[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(report)
