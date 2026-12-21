"""Compare the same decoded result through CPEX and a CPython regex."""
import asyncio
import math
import re
import statistics
import time

from cpex.framework import GlobalContext, PluginConfig, PluginContext, ToolPostInvokePayload
from streamredact_adapter.contextforge import StreamRedactPlugin


async def main():
    pattern = r"DEMO-[0-9]{6}"
    regex = re.compile(pattern)
    context = PluginContext(global_context=GlobalContext(request_id="demo"))
    plugin = StreamRedactPlugin(PluginConfig(
        name="demo", kind="demo", hooks=["tool_post_invoke"], config={"dlp_patterns": [pattern]}))
    print("mode,bytes,hits_per_KiB,p50_us,p95_us,p99_us,cpu_us")
    for size in (256, 1024, 65536, 1048576):
        for hits in (0, 1, 32):
            text = (("DEMO-123456 " * hits).ljust(1024, "x") * max(1, size // 1024))[:size]
            if size < 1024 and hits:
                continue
            original = {"content": [{"type": "text", "text": text}]}
            payload = ToolPostInvokePayload(name="logs", result=original)
            expected = {"content": [{"type": "text", "text": text.replace("DEMO-123456", "[REDACTED]")}]}
            for mode in ("cpython_re", "cpex_hook"):
                samples = []
                for i in range(105):
                    if i == 5:
                        start_cpu = time.process_time_ns()
                    start = time.perf_counter_ns()
                    if mode == "cpython_re":
                        output = {"content": [{"type": "text", "text": regex.sub("[REDACTED]", text)}]}
                    else:
                        result = await plugin.tool_post_invoke(payload, context)
                        output = result.modified_payload.result
                    elapsed = time.perf_counter_ns() - start
                    assert output == expected and payload.result == original
                    if i >= 5:
                        samples.append(elapsed)
                cpu = (time.process_time_ns() - start_cpu) / 100_000
                samples.sort()
                stats = (statistics.median(samples), *(samples[math.ceil(q * len(samples))-1] for q in (.95, .99)))
                print(mode, size, hits, *(round(v/1000, 2) for v in stats), round(cpu, 2), sep=",")


if __name__ == "__main__":
    asyncio.run(main())
