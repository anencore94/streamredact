"""Isolated single-client cost of decoding and inspecting a complete Chat body."""
import argparse
import csv
import json
import math
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
import time


# Synthetic fixtures only. Each pair differs near the end of the input.
CASES = {
    "one-regex": ("internal-12345", "internal-1234x"),
    "secrets": ("AKIA" + "A" * 16, "AKIA" + "A" * 15),
    "pii-kr": ("010-1234-5678", "010-1234-567"),
    "pii-global": ("bob@example.org", "bob@example."),
    "finance": ("4111 1111 1111 1111", "4111 1111 1111 1112"),
}


def measure(name, size, outcome, repeats):
    from streamredact_adapter.gateway import _decode
    from streamredact_adapter.model import _ModelPolicy
    from streamredact_adapter.rules import load_agent_policy

    spec = {"dlp_patterns": ["internal-[0-9]{5}"]} if name == "one-regex" else {"dlp_presets": [name]}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "policy.json"
        path.write_text(json.dumps(spec))
        policy = _ModelPolicy(load_agent_policy(path), "demo", "chat")

    deny = outcome == "deny"
    tail = CASES[name][0 if deny else 1]
    skeleton = json.dumps({"model": "demo", "messages": [{"role": "user", "content": "@"}]}).encode()
    body = skeleton.replace(b"@", b"x" * (size - len(skeleton) - len(tail)) + b" " + tail.encode())
    if len(body) != size:
        raise ValueError("wrong body size")

    def check():
        if bool(policy.inspect(_decode(body))) != deny:
            raise RuntimeError(f"Unexpected decision for {name}/{outcome}")

    for _ in range(20):
        check()
    samples = []
    start = time.process_time_ns()
    for _ in range(repeats):
        tick = time.perf_counter_ns()
        check()
        samples.append(time.perf_counter_ns() - tick)
    cpu = time.process_time_ns() - start
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    samples.sort()
    return dict(policy=name, bytes=size, result=outcome, n=repeats,
                cpu_us=round(cpu / repeats / 1000, 3),
                peak_mib=round(peak / (1048576 if sys.platform == "darwin" else 1024), 2),
                **{f"p{p}_us": round(samples[math.ceil(repeats * p / 100) - 1] / 1000, 3)
                   for p in (50, 95, 99)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=1000)
    parser.add_argument("--policies", nargs="+", choices=CASES, default=list(CASES))
    parser.add_argument("--worker", nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 1 <= args.samples <= 100000:
        parser.error("Use 1 to 100000 samples")
    if args.worker:
        name, size, outcome = args.worker
        print(json.dumps(measure(name, int(size), outcome, args.samples)))
        return
    writer = None
    for name in args.policies:
        for size in (1024, 65536, 1048576):
            for outcome in ("allow", "deny"):
                row = json.loads(subprocess.check_output([
                    sys.executable, "-I", __file__, "--samples", str(args.samples),
                    "--worker", name, str(size), outcome]))
                if writer is None:
                    writer = csv.DictWriter(sys.stdout, fieldnames=list(row), lineterminator="\n")
                    writer.writeheader()
                writer.writerow(row)
                sys.stdout.flush()


if __name__ == "__main__":
    main()
