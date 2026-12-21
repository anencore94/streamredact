"""Run paired LiteLLM to MCP dispatch benchmarks in isolated wheel processes."""
import argparse
import csv
import math
from pathlib import Path
import statistics
import subprocess
import sys

HERE = Path(__file__).resolve().parent
PAIRS = (
    ("Chat decoder vs orjson", "prefix-after-orjson", "prefix-after-installed"),
    ("Responses selection vs model_dump", "response-dump", "response-direct"),
    ("Messages copy vs JSON", "messages-json", "messages-snapshot"),
    ("Messages copy vs orjson", "messages-orjson", "messages-snapshot"),
)
BASE = "clean late escapes newlines dense nested integer unicode early"
MIXED = BASE + " flags flags-late float nested-last"
DENIED = set("early late dense nested flags-late one-escaped varied-deny transition-deny".split())


def config(name):
    family, mode = name.rsplit("-", 1)
    if family == "prefix-after":
        return ["--scalars", "--prefix", "--decoder", mode], MIXED + " dense-miss one-escaped", {}, {}
    if family == "irregular":
        return ["--irregular", "--decoder", mode], "varied varied-deny transition transition-deny", {}, {}
    if family == "response":
        return ["--responses", mode], BASE, {"selection": mode}, {"output_items": ("1", "32")}
    if family == "messages":
        return ["--messages", mode, "--scalars"], MIXED, {"snapshot": mode}, {}
    if family == "stream":
        return ["--messages", "stream"], BASE, {}, {"fragment_chars": ("256", "8192")}
    raise ValueError(name)


def read(path, samples, *, workload=None):
    args, cases, labels, variants = config(workload or path.stem)
    axis, values = next(iter(variants.items()), ("", ("",)))
    sizes = ("16384", "2097152", "4194304") if "--irregular" in args else ("256", "1048576")
    expected = {(size, case, workers, variant) for size in sizes
                for case in cases.split() for workers in ("1", "4") for variant in values}
    rows = {}
    metrics_columns = ["p50_us", "p95_us", "p99_us", "cpu_us", "calls_s", "cumulative_rss_mib"]
    columns = [*labels, *variants, "bytes", "case", "workers", "decision", "samples", *metrics_columns]
    with path.open(newline="") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames != columns:
            raise ValueError(f"{path} unexpected columns")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"{path}:{reader.line_num} unexpected field count")
            key = row["bytes"], row["case"], row["workers"], row.get(axis, "")
            verdict = "deny" if row["case"] in DENIED else "allow"
            metrics = [float(row[k]) for k in metrics_columns]
            if (key not in expected or row["decision"] != verdict or int(row["samples"]) != samples
                    or any(row[k] != v for k, v in labels.items())
                    or not all(math.isfinite(v) and v > 0 for v in metrics)
                    or not metrics[0] <= metrics[1] <= metrics[2]):
                raise ValueError(f"{path}:{reader.line_num} invalid or duplicate result {key}")
            expected.remove(key)
            rows[key] = metrics
    if expected:
        raise ValueError(f"{path} missing {len(expected)} results")
    return rows


def compare(label, baseline, candidate):
    if baseline.keys() != candidate.keys():
        raise ValueError(f"{label} unmatched cases")
    speeds = [candidate[k][4] / baseline[k][4] for k in baseline]
    tails = sum(candidate[k][2] > baseline[k][2] * 1.05 for k in baseline)
    print(f"| {label} | {sum(x > 1 for x in speeds)}/{len(speeds)} | {statistics.median(speeds):.2f}x "
          f"| {sum(x < .95 for x in speeds)} | {tails} |")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, help="create a new directory with fresh CSVs instead of reading fixtures")
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    if args.smoke and not args.run:
        parser.error("--smoke requires --run")
    samples = 16 if args.smoke else 200
    folder = args.run or HERE
    pairs = list(PAIRS)
    if args.run:
        pairs.append(("Irregular Unicode vs orjson", "irregular-orjson", "irregular-installed"))
        folder.mkdir(parents=True)
        names = dict.fromkeys([name for _, a, b in pairs for name in (a, b)] + ["stream-after"])
        for name in names:
            cmd = [sys.executable, "-I", str(HERE / "mcp_arguments.py"), "--samples", str(samples), *config(name)[0]]
            with (folder / f"{name}.csv").open("x") as out:
                subprocess.run(cmd, stdout=out, check=True)
        read(folder / "stream-after.csv", samples)
    else:
        pairs.append(("Messages stream vs previous wheel", "stream-before", "stream-after"))
    print(f"LiteLLM to in-memory MCP sink, {samples} samples per case. "
          "Positive and negative fixtures checked. Smoke timings are diagnostic only.\n")
    print("| Comparison | Throughput wins | Median ratio | Throughput losses >5% | p99 increases >5% |")
    print("| --- | ---: | ---: | ---: | ---: |")
    for label, a, b in pairs:
        compare(label, read(folder / f"{a}.csv", samples), read(folder / f"{b}.csv", samples))


if __name__ == "__main__":
    main()
