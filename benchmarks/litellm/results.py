"""Measure the installed unified request hook with tool result history."""
import asyncio
import math
import statistics
import time

from litellm.exceptions import GuardrailRaisedException
from streamredact_adapter.litellm import StreamRedactGuardrail


async def measure():
    hook = StreamRedactGuardrail(guardrail_name="bench", dlp_patterns=["DEMO-[0-9]{6}"])
    print("bytes,case,p50_us,p95_us,p99_us,cpu_us")
    for size in (64, 1 << 20):
        def repeat(unit, end="", size=size):
            return unit * ((size - 11 - len(end)) // len(unit)) + end

        for case, suffix in [
            ("clean", "DEMO-12345X"), ("escaped", r"DEMO-12345\u0036"),
            ("dense", r"DEMO-123456" * (size // 32)), ("newlines", r"\n" * (size // 8)),
            ("rows", repeat(r'column\tvalue\n')),
            ("logs", repeat(r'GET \"index.html\" 200 OK\n')),
            ("mixed", repeat(r'\n\t\r\\', r"DEMO-12345\u0036")),
            ("unicode", repeat(r"\u0041")),
        ]:
            text = '{"note":"' + "x" * (size - len(suffix) - 11) + suffix + '"}'
            assert len(text) == size
            request = {"messages": [{"role": "tool", "content": text}]}
            timings = []
            for i in range(-10, 200):
                if i == 0:
                    cpu = time.process_time_ns()
                start = time.perf_counter_ns()
                try:
                    result = await hook.apply_guardrail(
                        inputs={"texts": [text]}, request_data=request.copy(), input_type="request"
                    )
                except GuardrailRaisedException:
                    assert case in ("escaped", "dense", "mixed")
                else:
                    assert case in ("clean", "newlines", "rows", "logs", "unicode") and result["texts"] == [text]
                if i >= 0:
                    timings.append((time.perf_counter_ns() - start) / 1000)
            cost = (time.process_time_ns() - cpu) / 1000 / len(timings)
            timings.sort()
            values = [statistics.median(timings), *(timings[math.ceil(q * len(timings)) - 1]
                                                   for q in (0.95, 0.99)), cost]
            print(size, case, *(round(v, 2) for v in values), sep=",")


if __name__ == "__main__":
    asyncio.run(measure())
