"""Measure the installed LiteLLM hook on fresh, already decoded text."""
import asyncio
import csv
import math
import statistics
import sys
import time
import tracemalloc

from litellm.exceptions import GuardrailRaisedException
from streamredact_adapter.litellm import StreamRedactGuardrail


def fixture(size, workload):
    marker = "DEMO-123456"
    if workload == "frequent":
        text = (marker + " ").ljust(128) * (size // 128)
        return text.encode(), text.replace(marker, "[REDACTED:pattern/0]"), True
    tail = marker if workload in ("late", "unicode") else "DEMO-12345X"
    unit = "한🙂 " if workload == "unicode" else "x"
    count = (size - len(tail) - 1) // len(unit.encode())
    prefix = unit * count
    text = prefix + " " * (size - len(prefix.encode()) - len(tail)) + tail
    return text.encode(), text.replace(marker, "[REDACTED:pattern/0]"), marker in text


async def sample(hook, side, text, deny, expected, *, trace=False):
    inputs = {"texts": [text]}
    if trace:
        tracemalloc.start()
    work = time.process_time_ns()
    start = time.perf_counter_ns()
    try:
        reply = await hook.apply_guardrail(inputs, {}, side)
    except GuardrailRaisedException as error:
        elapsed = time.perf_counter_ns() - start
        cpu = time.process_time_ns() - work
        if not deny or "pattern/0" not in str(error):
            raise
    else:
        elapsed = time.perf_counter_ns() - start
        cpu = time.process_time_ns() - work
        if deny or reply["texts"] != [expected]:
            raise AssertionError("unexpected decision or mask")
    finally:
        if trace:
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
    return elapsed, cpu, peak if trace else 0


async def main():
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["side", "action", "bytes", "workload", "samples", "p50_us", "p95_us",
                     "p99_us", "cpu_mean_us", "python_peak_bytes"])
    for side, action in (("request", "block"), ("request", "mask"), ("response", "mask")):
        hook = StreamRedactGuardrail(guardrail_name="bench", dlp_action=action,
                                     dlp_patterns=[r"DEMO-[0-9]{6}\b"])
        for size in (256, 1 << 20):
            for workload in ("clean", "late", "frequent", "unicode"):
                raw, expected, matched = fixture(size, workload)
                if len(raw) != size or matched != (workload != "clean"):
                    raise AssertionError("wrong fixture")
                deny = matched and (side == "response" or action == "block")
                times, costs = [], []
                for i in range(210):
                    wall, cpu, _ = await sample(hook, side, raw.decode(), deny, expected)
                    if i >= 10:
                        times.append(wall)
                        costs.append(cpu)
                times.sort()
                _, _, peak = await sample(hook, side, raw.decode(), deny, expected, trace=True)
                writer.writerow([side, action, size, workload, len(times),
                                 *(times[math.ceil(p * len(times)) - 1] / 1000 for p in (.50, .95, .99)),
                                 round(statistics.mean(costs) / 1000, 3), peak])


if __name__ == "__main__":
    asyncio.run(main())
