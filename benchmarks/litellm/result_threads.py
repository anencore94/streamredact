"""Decoded JSON tool result fields only. Run each engine in a fresh process."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import math
import re
import resource
import sys
import threading
import time

from streamredact_adapter.agent import _json_fields, _load_json
from streamredact_native import Scanner

RULE = "DEMO-[0-9]{6}"
RX = re.compile(RULE, re.ASCII | re.IGNORECASE)
SCANNER = Scanner([RULE])


def decision(engine, text):
    if engine == "native":
        hits = SCANNER._result_rules(text)
        if hits is not None:
            return bool(hits)
    if engine == "orjson-regex":
        # Valid fixtures only. orjson does not preserve duplicate keys.
        return any(fast_rx.search(v) for v in _json_fields(orjson.loads(text)))
    fields = _json_fields(_load_json(text))
    if engine == "native":
        return any(SCANNER.scan_chunks([v.encode()]) is not None for v in fields)
    return any(RX.search(v) for v in fields)


def fixtures(size):
    for case, unit in [
        ("plain", "x"), ("logs", r"log\trow\n"), ("unicode", r"\u0058"),
        ("korean", r"\ud55C\uAE00"), ("surrogates", r"\ud83D\uDE03"),
        ("mixed", r"row\t\u0041\n\u20aC"), ("nested", "x"), ("blocks", "x"), ("numeric", "x"),
    ]:
        header, tail = {
            "nested": ('{"ctx":{"note":"', '"}}'),
            "blocks": ('[{"type":"text","text":"public"},{"type":"text","text":"', '"}]'),
            "numeric": ('{"count":2,"content":[{"text":"', '"}]}'),
        }.get(case, ('{"note":"', '"}'))
        width = size - len(header) - len(tail) - 16
        base = header + unit * (width // len(unit)) + "x" * (width % len(unit))
        texts = [base + suffix + tail for suffix in (r"DEMO-12345\u0058", r"demo-12345\u0036")]
        assert all(len(t) == size for t in texts)
        yield case, texts


def measure(engine, clients, size, case, texts):
    gate = threading.Barrier(clients)
    count = 120 if size > 256 else 20000

    def work(_):
        for i in range(8):
            assert decision(engine, texts[i % 2]) == bool(i % 2)
        gate.wait(timeout=30)
        start = time.perf_counter_ns()
        cpu = time.thread_time_ns()
        elapsed = []
        for i in range(count):
            t = time.perf_counter_ns()
            actual = decision(engine, texts[i % 2])
            elapsed.append(time.perf_counter_ns() - t)
            if actual != bool(i % 2):
                raise AssertionError((engine, case, size, i % 2, actual))
        return start, time.perf_counter_ns(), time.thread_time_ns() - cpu, elapsed

    with ThreadPoolExecutor(clients) as pool:
        runs = list(pool.map(work, range(clients)))
    vals = sorted(v for run in runs for v in run[3])
    latency = [round(vals[math.ceil(len(vals) * q) - 1] / 1000, 3) for q in (0.5, 0.95, 0.99)]
    cpu = sum(r[2] for r in runs) / len(vals) / 1000
    wall = max(r[1] for r in runs) - min(r[0] for r in runs)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(engine, clients, size, case, *latency, round(cpu, 3), round(len(vals) * 1e9 / wall),
          rss // 1024 if sys.platform == "darwin" else rss, sep=",")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=("native", "python", "orjson-regex"))
    args = parser.parse_args()
    if args.engine == "orjson-regex":
        import orjson
        import regex

        fast_rx = regex.compile(RULE, regex.ASCII | regex.IGNORECASE)
    print("engine,threads,bytes,case,p50_us,p95_us,p99_us,cpu_us,requests_s,process_peak_kib")
    for threads in (1, 4):
        for length in (256, 1 << 20):
            for name, payloads in fixtures(length):
                measure(args.engine, threads, length, name, payloads)
