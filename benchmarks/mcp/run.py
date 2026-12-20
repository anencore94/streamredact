"""Synthetic MCP post-invoke and wire workloads. Each row runs in a fresh process."""
import asyncio
import gc
import hashlib
import io
import resource
import statistics
import subprocess
import sys
import time

from cpex.framework import GlobalContext, PluginConfig, PluginContext, ToolPostInvokePayload
from cpex_pii_filter.pii_filter import PIIFilterPlugin
from streamredact_adapter.contextforge import StreamRedactPlugin
from streamredact_native import Scanner

PATTERN = r"user[0-9]{4}@example\.com"
SECRET = b"user1234@example.com"
MASK = b"[REDACTED]"
PREFIX = b'{"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"'
END = b'"}]}}'


class Sink:
    def __init__(self, verify):
        self.first = None
        self.digest = hashlib.sha256() if verify else None

    def write(self, data):
        if self.first is None:
            self.first = time.perf_counter()
        if self.digest is not None:
            self.digest.update(data)
        return len(data)


async def run(mode, size, hits):
    unit = ((SECRET if hits else b"user1234 example.com") + b" log ").ljust(1024)
    data = unit * (size // 1024)
    expected = hashlib.sha256()
    if mode == "wire":
        expected.update(PREFIX)
    for _ in range(size // 1024):
        expected.update(unit.replace(SECRET, MASK))
    if mode == "wire":
        expected.update(END)
        source = io.BytesIO(b"".join([PREFIX, data, END]))
        scanner = Scanner([PATTERN], [])
    else:
        cls = StreamRedactPlugin if mode == "hook" else PIIFilterPlugin
        options = {"dlp_patterns": [PATTERN]} if mode == "hook" else {
            "detect_" + key: key == "email" for key in (
                "email", "ssn", "bsn", "credit_card", "phone", "ip_address", "date_of_birth",
                "passport", "driver_license", "bank_account", "medical_record")
        }
        plugin = cls(PluginConfig(name="demo", kind="demo", hooks=["tool_post_invoke"], config=options))
        context = PluginContext(global_context=GlobalContext(request_id="demo"))
        payload = ToolPostInvokePayload(name="logs", result={
            "content": [{"type": "text", "text": data.decode()}]})
    del data
    gc.collect()
    rows = []
    misses = false_positives = 0
    for i in range(6):
        sink = Sink(i == 0)
        cpu = time.process_time()
        start = time.perf_counter()
        if mode == "wire":
            source.seek(0)
            scanner.redact_json(source, sink, ["$.result.content[*].text"], replacement=MASK.decode())
        else:
            result = await plugin.tool_post_invoke(payload, context)
            assert result.continue_processing
            output = (result.modified_payload or payload).result["content"][0]["text"]
            sink.first = time.perf_counter()
        elapsed = time.perf_counter() - start
        used = time.process_time() - cpu
        if mode != "wire":
            if not i:
                sink.write(output.encode())
            del output, result
        if not i and sink.digest.digest() != expected.digest():
            misses += hits
            false_positives += 1 - hits
        if i:
            rows.append((elapsed, sink.first - start, used))
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024)
    print(mode, size, hits, *(round(statistics.median(x)*1000, 4) for x in zip(*rows)),
          round(rss, 1), misses, false_positives, sep=",", flush=True)
    assert not (misses or false_positives)


if __name__ == "__main__":
    if len(sys.argv) == 4:
        asyncio.run(run(sys.argv[1], int(sys.argv[2]), int(sys.argv[3])))
    else:
        print("mode,text_bytes,hits_per_KiB,ms,first_ms,cpu_ms,peak_MiB,positive_mismatch,negative_mismatch", flush=True)
        for n in (1024, 64*1024, 1024**2, 10*1024**2, 100*1024**2):
            for h in (0, 1):
                for m in (["wire"] if n > 10*1024**2 else ["pii", "hook", "wire"]):
                    subprocess.run([sys.executable, __file__, m, str(n), str(h)], check=True)
