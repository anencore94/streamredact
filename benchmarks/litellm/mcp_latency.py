"""Repeat short and early-exit Chat decisions under thread contention."""

import csv
import os
import sys
from unittest.mock import patch

os.environ.update(LITELLM_LOCAL_MODEL_COST_MAP="True", LITELLM_TELEMETRY="False")

import orjson  # noqa: E402
from streamredact_adapter import litellm_mcp  # noqa: E402

import mcp_arguments as bench  # noqa: E402


def main():
    guard = bench.LiteLLMTools([r"DEMO-[0-9]{6}"])
    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow("repeat,engine,bytes,case,workers,decision,samples,p50,p95,p99,cpu,rate,rss".split(","))
    for repeat in range(6):
        for size, case, workers in ((16384, "varied", 4), (16384, "transition", 4),
                                    (1048576, "early", 4), (1048576, "integer", 1)):
            bench.SAMPLES = 4096 if size == 16384 else 512
            engines = ("installed", "orjson")
            for engine in engines if repeat % 2 == 0 else reversed(engines):
                if engine == "installed":
                    row = bench.run(guard, size, case, workers)
                else:
                    # Valid synthetic fixtures only. This control loses duplicate rejection.
                    with (
                        patch.object(litellm_mcp, "_inspect_object", lambda *_: None),
                        patch.object(litellm_mcp, "_tool_scalar_object", orjson.loads),
                        patch.object(litellm_mcp, "_load_json", orjson.loads),
                    ):
                        row = bench.run(guard, size, case, workers)
                out.writerow([repeat, engine, *row])
                sys.stdout.flush()


if __name__ == "__main__":
    main()
