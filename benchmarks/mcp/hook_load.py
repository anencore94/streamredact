"""One process per engine, worker count, size and fixture. No network."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import math
import re
import resource
import statistics
import subprocess
import sys
import threading
import time

from cpex.framework import GlobalContext, PluginConfig, PluginContext, ToolPostInvokePayload
from streamredact_adapter.agent import _json_fields, _result_fields
from streamredact_adapter.contextforge import StreamRedactPlugin
from streamredact_adapter.interceptors import ToolPolicy

PATTERN = r"DEMO-[0-9]{6}"
RX = re.compile(PATTERN, re.IGNORECASE | re.ASCII)


class Reference(ToolPolicy):
    """Same CPEX hook and result traversal, swapping in Python's regex engine."""

    def check(self, value):
        for field in _json_fields(value):
            if any(RX.search(s) for s in _result_fields(field)):
                raise ValueError("restricted field")

    def _mask(self, value, depth=0):
        if not isinstance(value, str):
            return super()._mask(value, depth)
        if depth > 32:
            raise ValueError("nesting limit")
        masked = RX.sub("[REDACTED]", value)
        if masked != value or value.lstrip().startswith(("{", "[", '"')):
            self.check(masked)
        return masked


def fixture(size, case):
    if case in ("nested", "unicode", "array"):
        prefix, end = {
            "nested": ('{"rows":[{"note":"', r'DEMO-12345\u0058"}],"count":1}'),
            "unicode": ('{"note":"', r'DEMO-12345\u0036"}'),
            "array": ('[{"text":"a"},{"text":"', r'DEMO-12345\u0036"}]'),
        }[case]
        unit = r"\ud55c\uae00" if case == "unicode" else "x"
        width = size - len(prefix) - len(end)
        text = prefix + unit * (width // len(unit)) + "x" * (width % len(unit)) + end
        return [text], [text] if case == "nested" else None
    if case == "escaped":
        suffix = r'DEMO-12345\u0036"}'
        return ['{"x":"' + "x" * (size - 6 - len(suffix)) + suffix], None
    if case == "split":
        return ["x" * (size - 11) + "DEMO-", "123456"], None
    count = {"clean": 0, "sparse": 1, "dense": 32}[case]
    text = (("DEMO-123456 " * count).ljust(1024, "x") * max(1, size // 1024))[:size-11] + "DEMO-12345x"
    return [text], [text.replace("DEMO-123456", "[REDACTED]")]


def worker(engine, workers, size, case, samples_per_run=100):
    if workers < 1 or samples_per_run < 1 or samples_per_run % workers:
        raise ValueError("samples must be a positive multiple of workers")
    plugin = StreamRedactPlugin(PluginConfig(
        name="bench", kind="bench", hooks=["tool_post_invoke"],
        config={"dlp_patterns": [PATTERN], "dlp_join_text_blocks": True}))
    if engine == "re":
        plugin.tools = Reference([PATTERN], join_text_blocks=True)
    parts, expected = fixture(size, case)
    assert sum(map(len, parts)) == size
    start = threading.Barrier(workers, timeout=60)
    stop = threading.Barrier(workers, timeout=60)

    async def loop(index):
        context = PluginContext(global_context=GlobalContext(request_id=str(index)))
        payload = ToolPostInvokePayload(name="logs", result={
            "content": [{"type": "text", "text": s} for s in parts]})
        samples = []
        for i in range(5 + samples_per_run // workers):
            if i == 5:
                start.wait()
                cpu = time.thread_time_ns()
                begin = time.perf_counter_ns()
            t = time.perf_counter_ns()
            result = await plugin.tool_post_invoke(payload, context)
            elapsed = time.perf_counter_ns() - t
            if i >= 5:
                samples.append(elapsed / 1000)
            if expected is None:
                if result.continue_processing or result.modified_payload or result.violation.code != "TOOL_DENIED":
                    raise AssertionError("missed denial")
            elif not result.continue_processing or [
                    b["text"] for b in result.modified_payload.result["content"]] != expected:
                raise AssertionError("incorrect replacement or false positive")
        end = time.perf_counter_ns()
        cpu = time.thread_time_ns() - cpu
        stop.wait()
        if [b["text"] for b in payload.result["content"]] != parts:
            raise AssertionError("mutated input")
        return samples, begin, end, cpu

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(lambda i: asyncio.run(loop(i)), range(workers)))
    times = sorted(t for r in rows for t in r[0])
    wall = max(r[2] for r in rows) - min(r[1] for r in rows)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1048576 if sys.platform == "darwin" else 1024)
    print(engine, workers, size, case, len(times), *(round(x, 2) for x in (
        statistics.median(times), times[math.ceil(.95*len(times))-1], times[math.ceil(.99*len(times))-1],
        sum(r[3] for r in rows)/len(times)/1000, len(times)*1e9/wall, rss)), sep=",", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", nargs=4)
    parser.add_argument("--samples", type=int, default=100, help="timed calls across all threads per condition")
    parser.add_argument("--masks-only", action="store_true", help="only sparse and dense result masks")
    parser.add_argument("--native-only", action="store_true")
    parser.add_argument("--embedded", action="store_true", help="include embedded JSON and plain controls")
    args = parser.parse_args()
    if args.worker:
        engine, threads, size, case = args.worker
        worker(engine, int(threads), int(size), case, args.samples)
    else:
        print("engine,workers,bytes,case,n,p50_us,p95_us,p99_us,cpu_us,calls_s,peak_rss_MiB", flush=True)
        cases = ("clean", "sparse", "dense", "split", "escaped")
        if args.masks_only:
            cases = ("sparse", "dense")
        elif args.embedded:
            cases += ("nested", "unicode", "array")
        for size in (256, 1048576):
            for case in cases:
                for threads in (1, 4):
                    for engine in (("native",) if args.native_only else ("re", "native")):
                        subprocess.run([sys.executable, "-I", __file__, "--worker",
                                        engine, str(threads), str(size), case, "--samples", str(args.samples)], check=True)
