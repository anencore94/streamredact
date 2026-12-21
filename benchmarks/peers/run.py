"""Offline scorer for native scanners. Only synthetic labels and metrics leave the workers."""

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import tomllib
from pathlib import Path

import corpus

HERE = Path(__file__).resolve().parent
BINARY = Path(os.environ.get("CARGO_TARGET_DIR", HERE / "target")) / "release/streamredact-comparison"
METRICS = ("ops_s", "p50_us", "p95_us", "p99_us", "cpu_us_op", "peak_rss_mib")


def score(cases, verdicts):
    if len(cases) != len(verdicts) or any(type(v) is not bool for v in verdicts):
        raise ValueError("expected a boolean for every case")
    if len({case.name for case in cases}) != len(cases):
        raise ValueError("duplicate case ID")
    totals = {"tp": 0, "fp": 0, "tn": 0, "fn": 0}
    errors = []
    for case, observed in zip(cases, verdicts):
        correct = case.deny == observed
        totals[("t" if correct else "f") + ("p" if observed else "n")] += 1
        if not correct:
            errors.append(case.name)
    positives = totals["tp"] + totals["fn"]
    negatives = totals["fp"] + totals["tn"]
    return {**totals, "recall": totals["tp"] / positives if positives else None,
            "false_positive_rate": totals["fp"] / negatives if negatives else None,
            "errors": errors}


def scores(cases, verdicts):
    result = {"all": score(cases, verdicts)}
    for family in sorted({c.family for c in cases} - {"all"}):
        selected = [(c, v) for c, v in zip(cases, verdicts) if c.family == family]
        result[family] = score(*zip(*selected))
    return result


def native(engine, rules, *, binary=BINARY, **fields):
    request = {"engine": engine, "profile": "custom" if rules else "coverage",
               "patterns": corpus.custom_rules(rules) if rules else corpus.COVERAGE, **fields}
    result = subprocess.run([str(binary)], input=json.dumps(request), capture_output=True, text=True,
                            timeout=180, env={**os.environ, "RAYON_NUM_THREADS": "1"})
    if result.returncode:
        raise RuntimeError(f"failed {engine} profile {rules}: {result.stderr[-500:]}")
    return json.loads(result.stdout)


def summary(rows):
    return {key: round(statistics.median(r[key] for r in rows), 3) for key in METRICS}


def metadata():
    return {"corpus_sha256": corpus.fingerprint(), "platform": platform.platform(),
            "python": platform.python_version(), "logical_cpus": os.cpu_count()}


def native_versions():
    packages = tomllib.loads((HERE / "Cargo.lock").read_text())["package"]
    by_name = {p["name"]: p for p in packages}
    siphon = by_name["siphon-core"]
    return {"stream": by_name["streamredact"]["version"], "ark": by_name["patronus-ark-core"]["version"],
            "siphon": siphon["version"] + "+" + siphon["source"].split("#")[-1][:7],
            "regex_set": by_name["regex"]["version"]}


def run(smoke=False):
    output = {**metadata(), "coverage": {}, "custom": {}, "timing": [],
              "versions": native_versions(),
              "rustc": subprocess.check_output(["rustc", "-V"], text=True).strip(),
              "rayon_threads": 1, "smoke": smoke}
    cases = list(corpus.coverage())
    for engine in ("stream", "ark", "siphon"):
        verdicts = native(engine, 0, cases=[c.text for c in cases])
        output["coverage"][engine] = scores(cases, verdicts)
        print(engine, output["coverage"][engine]["all"], file=sys.stderr, flush=True)
    for n in (1, 32, 128):
        cases = list(corpus.custom(n))
        output["custom"][str(n)] = {}
        for engine in ("stream", "siphon", "regex_set"):
            verdicts = native(engine, n, cases=[c.text for c in cases])
            observed = score(cases, verdicts)
            output["custom"][str(n)][engine] = observed
            if observed["errors"]:
                raise RuntimeError(f"custom controls failed for {engine}: {observed}")
    # Coverage detectors use different inventories. Report their default cost separately.
    for n in (0, 1, 32, 128):
        engines = ("stream", "siphon", "ark") if not n else ("stream", "siphon", "regex_set")
        for size in ([1024] if smoke else [1024, 65536, 1048576]):
            for workers in (1, 8):
                workloads = ["clean", "late"] if n else ["clean"]
                if n == 32:
                    workloads.append("near")
                for workload in workloads:
                    late = workload == "late"
                    text = corpus.payload(size, n, late, dense=workload == "near")
                    rounds = 2 if smoke else {1024: 1024, 65536: 256, 1048576: 64}[size] // workers
                    if not n:
                        rounds = min(rounds, 32 if workers == 1 else 4)
                    results = {e: [] for e in engines}
                    for rep in range(1 if smoke else 3):
                        for engine in engines[::1 if rep % 2 == 0 else -1]:
                            sample = native(engine, n, text=text, expected=late, workers=workers, rounds=rounds)
                            if sample["scans"] != rounds * workers:
                                raise RuntimeError("incomplete sample")
                            results[engine].append(sample)
                    for engine, samples in results.items():
                        row = {"engine": engine, "rules": n or "coverage", "bytes": size, "workers": workers,
                               "workload": workload, "scans_per_repeat": rounds * workers, "repeats": len(samples)}
                        output["timing"].append({**row, **summary(samples)})
                    print(n, size, workers, workload, file=sys.stderr, flush=True)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true")
    print(json.dumps(run(**vars(parser.parse_args())), indent=2))
