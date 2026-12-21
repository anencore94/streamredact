"""Alternate two comparison binaries against the same field controls."""

import argparse
import csv
import sys
from pathlib import Path

import fields
import run


def compare(baseline, candidate, output, *, repeats=5):
    binaries = [("baseline", baseline), ("candidate", candidate)]
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["rules", "bytes", "workers", "workload", "repeat", "path", *run.METRICS])
    for rules in (1, 32, 128):
        cases = fields.controls(rules)
        for label, binary in binaries:
            verdicts = run.native("stream", rules, binary=binary, cases=[c.text for c in cases])
            errors = run.score(cases, verdicts)["errors"]
            if errors:
                raise ValueError(f"{label} failed {errors}")
        for size in (1024, 1 << 20):
            for workers in (1, 4):
                for workload in fields.WORKLOADS:
                    text, matches = fields.payload(size, rules, workload)
                    count = 8192 if size == 1024 or workload == "frequent" else 512
                    for repeat in range(repeats):
                        for label, binary in binaries[::1 if repeat % 2 == 0 else -1]:
                            row = run.native("stream", rules, binary=binary, text=text,
                                             expected=matches > 0, workers=workers, rounds=count // workers)
                            if row["scans"] != count:
                                raise ValueError("incomplete sample")
                            writer.writerow([rules, size, workers, workload, repeat, label,
                                             *(round(row[key], 3) for key in run.METRICS)])
                output.flush()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    if args.baseline.samefile(args.candidate):
        parser.error("use separate builds")
    compare(args.baseline.resolve(), args.candidate.resolve(), sys.stdout)
