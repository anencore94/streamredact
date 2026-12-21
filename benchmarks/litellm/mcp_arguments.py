"""Time the installed MCP wrapper through LiteLLM's real OpenAI call converter."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import csv
import json
import math
import os
import random
import resource
import statistics
import sys
import threading
import time

from mcp.types import CallToolResult, TextContent
from streamredact_adapter.litellm_mcp import LiteLLMTools

RESULT = CallToolResult(content=[TextContent(type="text", text="ok")])
SAMPLES = 200


def irregular_fixture(size, kind):
    # Vary escape spellings and field lengths. Repeat only the first few
    # complete records in the "transition" case, then switch to irregular data.
    rng = random.Random(591)
    denied = kind.endswith("-deny")
    tag = r"DEMO-12345\u0036" if denied else r"DEMO-12345\u0058"
    prefix = '{"note":"'
    if kind.startswith("transition"):
        prefix += r"entry\u0020public|" * 512
    suffix = '","options":{"tag":"' + tag + '","weight":-3.125E-2,"active":true}}'
    width = size - len(prefix) - len(suffix)
    pieces = []
    escapes = (r'\t', r'\n', r'\u0020', r'\u0058', r'\uD83D\uDE00', r'\uD55C', r'\"', r'\\')
    while width >= 100:
        text = f"r{rng.randrange(8000)}" + "x" * rng.randrange(36) + rng.choice(escapes) + "|"
        pieces.append(text)
        width -= len(text)
    raw = prefix + "".join(pieces) + (" " * width) + suffix
    if len(raw.encode()) != size:
        raise AssertionError("wrong fixture size")
    return raw, denied


def fixture(size, kind):
    if kind.startswith(("varied", "transition")):
        return irregular_fixture(size, kind)
    unit = {"escapes": r"\u0078", "newlines": r"\n", "unicode": "한"}.get(kind, "x")
    suffix = {"late": r"DEMO-12345\u0036", "early": "DEMO-123456", "dense": r"DEMO-12345\u0036 ",
              "nested": r'{\"id\":\"DEMO-12345\\u0036\"}'}.get(kind, "DEMO-12345X")
    prefix = '{"note":"'
    end = '","count":1}' if kind == "integer" else '"}'
    if kind in ("flags", "flags-late"):
        prefix = '{"verbose":false,"note":"'
        end = '","count":-123,"cache":true,"cursor":null}'
        if kind == "flags-late":
            suffix = r"DEMO-12345\u0036"
    if kind == "float":
        end = '","weight":0.5}'
    if kind == "nested-last":
        end = '","config":{"include":true}}'
    if kind == "dense-miss":
        unit = r"DEMO-12345\u0058 "
    if kind == "one-escaped":
        prefix += r"DEMO-12345\u0036 "
    if kind == "early":
        prefix += suffix
        suffix = ""
    if kind == "dense":
        unit = suffix
    if kind == "nested":
        # Leading spaces remain legal JSON whitespace in the decoded field.
        unit = " "
    width = size - len(prefix + suffix + end)
    n, remainder = divmod(width, len(unit.encode()))
    raw = prefix + unit * n + " " * remainder + suffix + end
    if len(raw.encode()) != size:
        raise AssertionError("wrong fixture size")
    return raw, kind in ("early", "late", "dense", "nested", "flags-late", "one-escaped")


class Sink:
    calls = 0
    received = None

    async def call_tool(self, name, arguments):
        self.calls += 1
        self.received = (name, arguments)
        return RESULT


def responses_turn(raw, count):
    from openai.types.responses import Response, ResponseFunctionToolCall

    # Only the last call is authorized. Earlier siblings must not execute.
    calls = [ResponseFunctionToolCall(
        type="function_call", call_id=f"other_{i}", name="write", status="completed", arguments="{}",
    ) for i in range(count - 1)]
    calls.append(ResponseFunctionToolCall(
        type="function_call", call_id="chosen", name="read", status="completed", arguments=raw,
    ))
    return Response.model_construct(object="response", status="completed", output=calls,
                                    error=None, incomplete_details=None)


def message_turn(raw):
    from anthropic.types import Message, ToolUseBlock

    block = ToolUseBlock(id="chosen", type="tool_use", name="read", input=json.loads(raw))
    return Message.model_construct(id="message", type="message", role="assistant", stop_reason="tool_use", content=[block])


def message_events(raw, message, chunk):
    # Replay the SDK event sequence without timing HTTP or SDK parsing.
    from types import SimpleNamespace as Event

    block = message.content[0]
    initial = Event(type="tool_use", id=block.id, name=block.name, input={})
    yield Event(type="message_start", message=Event(id=message.id))
    yield Event(type="content_block_start", index=0, content_block=initial)
    for offset in range(0, len(raw), chunk):
        piece = raw[offset:offset + chunk]
        delta = Event(type="input_json_delta", partial_json=piece)
        yield Event(type="content_block_delta", index=0, delta=delta)
        yield Event(type="input_json", partial_json=piece)
    yield Event(type="content_block_stop", index=0, content_block=block)
    yield Event(type="message_delta", delta=Event(stop_reason="tool_use"))
    yield Event(type="message_stop", message=message)


def run(guard, size, kind, workers, responses=None, count=1, messages=None):
    raw, deny = fixture(size, kind)
    expected = ("read", json.loads(raw))

    def shape(obj):
        return [(key, type(value)) for key, value in obj.items()]

    expected_shape = shape(expected[1])
    request = {"type": "function", "function": {"name": "read", "arguments": raw}}
    if responses:
        turn = responses_turn(raw, count)
    elif messages:
        turn = message_turn(raw)
        if messages == "stream":
            from streamredact_adapter.messages import completed_tool_message

            events = tuple(message_events(raw, turn, count))
    barrier = threading.Barrier(workers, timeout=60)

    async def measure():
        sink = Sink()
        timings = []
        for i in range(5 + SAMPLES // workers):
            if i == 5:
                barrier.wait()
                start = time.perf_counter_ns()
                cpu = time.thread_time_ns()
            before = sink.calls
            t = time.perf_counter_ns()
            try:
                if responses:
                    response = turn.model_dump(mode="python") if responses == "dump" else turn
                    result = await guard.call_response_tool(sink, response, call_id="chosen", expected_name="read")
                elif messages:
                    final = completed_tool_message(events) if messages == "stream" else turn
                    result = await guard.call_message_tool(sink, final, tool_use_id="chosen", expected_name="read")
                else:
                    result = await guard.call_openai_tool(sink, request)
            except PermissionError as error:
                elapsed = time.perf_counter_ns() - t
                if not deny or sink.calls != before or str(error) != "Tool request denied":
                    raise
            else:
                elapsed = time.perf_counter_ns() - t
                if (deny or sink.calls != before + 1 or sink.received != expected
                        or shape(sink.received[1]) != expected_shape or result.content[0].text != "ok"):
                    raise AssertionError("incorrect decision, argument or result")
            if i >= 5:
                timings.append(elapsed / 1000)
        return timings, start, time.perf_counter_ns(), time.thread_time_ns() - cpu

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(lambda _: asyncio.run(measure()), range(workers)))
    times = sorted(t for row in rows for t in row[0])
    wall = max(row[2] for row in rows) - min(row[1] for row in rows)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1048576 if sys.platform == "darwin" else 1024)
    return [size, kind, workers, "deny" if deny else "allow", len(times),
            *(round(x, 3) for x in (statistics.median(times), times[math.ceil(.95 * len(times)) - 1],
                                    times[math.ceil(.99 * len(times)) - 1], sum(r[3] for r in rows) / len(times) / 1000,
                                    len(times) * 1e9 / wall, peak))]


if __name__ == "__main__":
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    os.environ["LITELLM_TELEMETRY"] = "False"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--irregular", action="store_true", help="variable escapes at 16 KiB, 2 MiB and 4 MiB")
    parser.add_argument("--scalars", action="store_true", help="include mixed scalar and fallback cases")
    parser.add_argument("--prefix", action="store_true", help="include escaped prefix hits and near misses")
    parser.add_argument("--decoder", choices=("installed", "orjson"), default="installed",
                        help="replace only the argument decoder in this synthetic process")
    parser.add_argument("--responses", choices=("direct", "dump"),
                        help="select a Responses call directly or after a full SDK model_dump")
    parser.add_argument("--messages", choices=("snapshot", "json", "orjson", "stream"),
                        help="compare private copies of decoded tool inputs or replay streamed Messages events")
    parser.add_argument("--samples", type=int, default=SAMPLES)
    args = parser.parse_args()
    if args.samples < 4 or args.samples % 4:
        parser.error("--samples must be a positive multiple of four")
    SAMPLES = args.samples
    if args.messages and (args.responses or args.decoder != "installed"):
        parser.error("--messages takes a decoded input and cannot use --responses or --decoder")
    cases = ("clean", "late", "escapes", "newlines", "dense", "nested", "integer", "unicode", "early")
    if args.scalars:
        cases += ("flags", "flags-late", "float", "nested-last")
    if args.prefix:
        cases += ("dense-miss", "one-escaped")
    sizes = (256, 1 << 20)
    if args.irregular:
        if args.scalars or args.prefix or args.responses or args.messages:
            parser.error("--irregular is a standalone Chat workload")
        cases = ("varied", "varied-deny", "transition", "transition-deny")
        sizes = (16384, 2 << 20, 4 << 20)
    guard = LiteLLMTools([r"DEMO-[0-9]{6}"])
    writer = csv.writer(sys.stdout, lineterminator="\n")
    extra = ["selection", "output_items"] if args.responses else []
    if args.messages:
        extra = ["snapshot"]
    if args.messages == "stream":
        extra = ["fragment_chars"]
    writer.writerow(extra + ["bytes", "case", "workers", "decision", "samples", "p50_us", "p95_us", "p99_us",
                     "cpu_us", "calls_s", "cumulative_rss_mib"])
    with ExitStack() as stack:
        if args.messages in ("json", "orjson"):
            # Isolate copying costs on the same finite, valid SDK input.
            from unittest.mock import patch
            from streamredact_adapter import litellm_mcp

            if args.messages == "orjson":
                import orjson

                def round_trip(value, seen):
                    return orjson.loads(orjson.dumps(value))
            else:
                def round_trip(value, seen):
                    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))

            stack.enter_context(patch.object(litellm_mcp, "_snapshot", round_trip))
        if args.decoder == "orjson":
            # Valid fixtures with unique keys only. Never use this substitution
            # for untrusted data because it removes duplicate-key rejection.
            from unittest.mock import patch
            import orjson
            from streamredact_adapter import litellm_mcp

            stack.enter_context(patch.object(litellm_mcp, "_inspect_object", lambda *_: None, create=True))
            stack.enter_context(patch.object(litellm_mcp, "_tool_scalar_object", orjson.loads))
            stack.enter_context(patch.object(litellm_mcp, "_load_json", orjson.loads))
        counts = (1, 32) if args.responses else (1,)
        if args.messages == "stream":
            counts = (256, 8192)
        for count in counts:
            prefix = [args.responses, count] if args.responses else []
            if args.messages:
                prefix = [count] if args.messages == "stream" else [args.messages]
            for size in sizes:
                for kind in cases:
                    for workers in (1, 4):
                        writer.writerow(prefix + run(guard, size, kind, workers, args.responses, count, args.messages))
                        sys.stdout.flush()
