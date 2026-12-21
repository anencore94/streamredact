"""Compare boolean decisions on decoded, synthetic gateway fields."""

import argparse
import hashlib
import json
import subprocess
import sys

import corpus
import run

ENGINES = ("stream", "siphon", "regex_set")
WORKLOADS = ("clean", "late", "near", "escaped", "frequent")


def payload(size, rules, workload):
    """Return the text and the exact number of policy matches."""
    if size % 256 or size < 256 or rules < 1 or workload not in WORKLOADS:
        raise ValueError("expected whole 256-byte records and a configured policy")
    if workload == "frequent":
        # Put the first hit near the end of the first record. Vary the
        # suffix so an engine that reports findings sees distinct values.
        text = "".join(f" LAB{rules-1:03}-{i:06} ".rjust(256, "x") for i in range(size // 256))
        return text, size // 256
    if workload == "escaped":
        # These are literal backslashes in the field. No JSON decoder is timed.
        block = r'public \"output\"\n C:\\temp\\demo '
        tail = f" LAB{rules-1:03}-123456"
        return (block * (size // len(block) + 1))[:size - len(tail)] + tail, 1
    late = workload == "late"
    return corpus.payload(size, rules, late, dense=workload == "near"), int(late)


def controls(rules):
    cases = list(corpus.custom(rules))
    for size in (1024, 1 << 20):
        for workload in WORKLOADS:
            text, hits = payload(size, rules, workload)
            cases.append(corpus.Case(f"{size}-{workload}", "field", text, hits > 0))
    return cases


def compare(smoke=False):
    yield {"kind": "environment", **run.metadata(), "versions": run.native_versions(),
           "rustc": subprocess.check_output(["rustc", "-V"], text=True).strip(),
           "smoke": smoke, "rayon_threads": 1}
    for rules in ((1,) if smoke else (1, 32, 128)):
        cases = controls(rules)
        for engine in ENGINES:
            verdicts = run.native(engine, rules, cases=[case.text for case in cases])
            result = run.score(cases, verdicts)
            yield {"kind": "controls", "rules": rules, "engine": engine, **result}
            if result["errors"]:
                raise RuntimeError(f"{engine} disagreed on {result['errors']}")
        for size in ((1024,) if smoke else (1024, 1 << 20)):
            for workload in WORKLOADS:
                text, matches = payload(size, rules, workload)
                digest = hashlib.sha256(text.encode()).hexdigest()
                for workers in (1, 4):
                    total = 8 if smoke else (4096 if size == 1024 else 128)
                    for repeat in range(1 if smoke else 3):
                        # Rotate the engine that goes first across trials.
                        for engine in ENGINES[repeat:] + ENGINES[:repeat]:
                            sample = run.native(engine, rules, text=text, expected=matches > 0,
                                                workers=workers, rounds=total // workers)
                            if sample["scans"] != total:
                                raise RuntimeError("incomplete trial")
                            yield {"kind": "timing", "rules": rules, "bytes": size,
                                   "workload": workload, "matches": matches, "sha256": digest,
                                   "workers": workers, "repeat": repeat, "engine": engine, **sample}
                    print(rules, size, workload, workers, file=sys.stderr, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true")
    for row in compare(**vars(parser.parse_args())):
        print(json.dumps(row, allow_nan=False), flush=True)
