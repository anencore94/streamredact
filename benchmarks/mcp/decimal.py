"""Compare identical plain-text tool result policies in isolated workers."""
import argparse
import math
import re
import resource
import statistics
import subprocess
import sys
import time


def fixture(size, rules, hits):
    tokens = [f"{'id' if i % 2 else 'ID'}{rules-1:02}-{'1' * (4 + i % 5)} " for i in range(hits)]
    # Unterminated short/long IDs, embedded IDs and an unconfigured prefix.
    misses = " ID00-123 ID00-123456789 XID00-1234 ID00-1234Z ID99-12345 "
    suffix = "." * (256 - len(misses) - sum(map(len, tokens))) + misses
    block = "".join(tokens) + suffix
    clean = "[REDACTED] " * hits + suffix
    return block * (size // 256), clean * (size // 256)


def worker(engine, size, rules, hits):
    patterns = [rf"\bID{i:02}-[0-9]{{4,8}}\b" for i in range(rules)]
    text, expected = fixture(size, rules, hits)
    if engine == "python_re":
        regex = re.compile("|".join(patterns), re.ASCII | re.IGNORECASE)

        def mask():
            if regex.search(text) is None:
                return text
            result = regex.sub("[REDACTED]", text)
            if regex.search(result) is not None:
                raise ValueError("residual match")
            return result
    else:
        from streamredact_adapter.interceptors import ToolPolicy
        policy = ToolPolicy(patterns)

        def mask():
            return policy._mask(text)

    wall = []
    cpu = []
    for i in range(105):
        start_cpu = time.process_time_ns()
        start = time.perf_counter_ns()
        output = mask()
        elapsed = time.perf_counter_ns() - start
        work = time.process_time_ns() - start_cpu
        if output != expected:
            raise ValueError("unexpected mask or false positive")
        if i >= 5:
            wall.append(elapsed / 1000)
            cpu.append(work / 1000)
    wall.sort()
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        peak /= 1024
    metrics = (statistics.median(wall), *(wall[math.ceil(q * len(wall))-1] for q in (.95, .99)),
               statistics.mean(cpu), peak)
    print(engine, size, rules, hits, *(round(x, 2) for x in metrics), sep=",")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", nargs=4)
    parser.add_argument("--native-only", action="store_true")
    args = parser.parse_args()
    if args.worker:
        worker(args.worker[0], *map(int, args.worker[1:]))
    else:
        print("engine,bytes,rules,hits_per_256B,p50_us,p95_us,p99_us,mean_cpu_us,peak_rss_KiB", flush=True)
        for n in (256, 65536, 1048576):
            for count in (1, 16):
                for density in (0, 1, 8):
                    for mode in (["native"] if args.native_only else ["native", "python_re"]):
                        subprocess.run([sys.executable, "-I", __file__, "--worker", mode,
                                        str(n), str(count), str(density)], check=True)
