"""StreamRedactGuardrail in a live LiteLLM proxy: Chat, Anthropic Messages and
Responses requests, provider replies, streamed replies and masking."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import yaml

from optional.bifrost_runtime import Provider, ProviderRequest, transcript

MASTER_KEY = "sk-streamredact-unified-test"
# Synthetic values assembled at runtime so repository scanners stay quiet.
AWS = "AKIA" + "Q7ZK3M2PLX4WN8RT"
CARD = "4111 1111 1111 1111"


class ProviderHandler(ProviderRequest):
    def do_POST(self):
        body = self.read_body()
        if body is None:
            return
        text = self.server.reply
        if isinstance(text, dict):
            return self.tool_reply(text["arguments"], body.get("stream"))
        middle = len(text) // 2
        parts = (text[:middle], text[middle:])
        if self.path.endswith("/responses"):
            payload = {
                "id": "resp_1", "object": "response", "created_at": 1, "status": "completed", "model": "demo",
                "output": [{"type": "message", "id": "msg_1", "status": "completed", "role": "assistant",
                            "content": [{"type": "output_text", "text": text, "annotations": []}]}],
                "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            }
            if body.get("stream"):
                self.events(
                    {"type": "response.created", "sequence_number": 0,
                     "response": {**payload, "status": "in_progress", "output": [], "usage": None}},
                    *({"type": "response.output_text.delta", "sequence_number": i, "item_id": "msg_1",
                       "output_index": 0, "content_index": 0, "delta": part}
                      for i, part in enumerate(parts, 1)),
                    {"type": "response.completed", "sequence_number": 3, "response": payload},
                )
                return
            return self.respond(json.dumps(payload).encode())
        if body.get("stream"):
            chunks = [
                {"choices": [{"index": 0, "delta": {"role": "assistant", "content": part}, "finish_reason": None}]}
                for part in parts
            ] + [{"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]
            raw = b"".join(
                b"data: " + json.dumps({"id": "c1", "object": "chat.completion.chunk", "created": 1,
                                        "model": "demo", **c}).encode() + b"\n\n" for c in chunks
            ) + b"data: [DONE]\n\n"
            return self.respond(raw, "text/event-stream")
        self.respond(json.dumps({
            "id": "c1", "object": "chat.completion", "created": 1, "model": "demo",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }).encode())

    def tool_reply(self, args, stream):
        # Split within the Unicode escape. Neither fragment is a JSON object.
        cut = args.index("\\u") + 4
        parts = (args[:cut], args[cut:])
        if self.path.endswith("/responses"):
            tool = {"type": "function_call", "id": "fc_1", "call_id": "call_1",
                    "name": "lookup", "arguments": args, "status": "completed"}
            payload = {"id": "resp_1", "object": "response", "created_at": 1,
                       "status": "completed", "model": "demo", "output": [tool],
                       "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}
            if not stream:
                return self.respond(json.dumps(payload).encode())
            return self.events(
                {"type": "response.created", "sequence_number": 0,
                 "response": {**payload, "status": "in_progress", "output": [], "usage": None}},
                {"type": "response.output_item.added", "sequence_number": 1, "output_index": 0,
                 "item": {**tool, "arguments": "", "status": "in_progress"}},
                *({"type": "response.function_call_arguments.delta", "sequence_number": i,
                   "item_id": "fc_1", "output_index": 0, "delta": part} for i, part in enumerate(parts, 2)),
                {"type": "response.function_call_arguments.done", "sequence_number": 4,
                 "item_id": "fc_1", "output_index": 0, "arguments": args, "name": "lookup"},
                {"type": "response.output_item.done", "sequence_number": 5, "output_index": 0, "item": tool},
                {"type": "response.completed", "sequence_number": 6, "response": payload})
        common = {"id": "chatcmpl_1", "created": 1, "model": "demo"}
        tool = {"id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": args}}
        if not stream:
            message = {"role": "assistant", "content": None, "tool_calls": [tool]}
            return self.respond(json.dumps({**common, "object": "chat.completion",
                "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}).encode())
        deltas = [
            {"role": "assistant", "tool_calls": [{**tool, "index": 0,
             "function": {"name": "lookup", "arguments": parts[0]}}]},
            {"tool_calls": [{"index": 0, "function": {"arguments": parts[1]}}]}, {},
        ]
        raw = b""
        for delta in deltas:
            choice = {"index": 0, "delta": delta, "finish_reason": None if delta else "tool_calls"}
            raw += b"data: " + json.dumps({**common, "object": "chat.completion.chunk",
                                           "choices": [choice]}).encode() + b"\n\n"
        return self.respond(raw + b"data: [DONE]\n\n", "text/event-stream")


@contextmanager
def proxy(guardrail_params):
    with TemporaryDirectory(prefix="streamredact-unified-") as tmp, Provider(ProviderHandler) as provider:
        provider.reply = "ok"
        thread = threading.Thread(target=provider.serve_forever, daemon=True)
        thread.start()
        config = {
            "model_list": [{"model_name": "demo", "litellm_params": {
                "model": "openai/demo", "api_key": "loopback-test",
                "api_base": f"http://127.0.0.1:{provider.server_port}/v1"}}],
            "guardrails": [{"guardrail_name": "streamredact", "litellm_params": {
                "guardrail": "streamredact_adapter.litellm.StreamRedactGuardrail",
                "mode": ["pre_call", "post_call"], "default_on": True, **guardrail_params}}],
            "litellm_settings": {"telemetry": False},
            "general_settings": {"master_key": MASTER_KEY, "disable_model_info_refresh": True},
        }
        path = Path(tmp) / "config.yaml"
        path.write_text(yaml.safe_dump(config))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", tmp),
               "LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_TELEMETRY": "False"}
        log = (Path(tmp) / "proxy.log").open("w+")
        process = subprocess.Popen(
            [sys.executable, "-m", "litellm.proxy.proxy_cli", "--config", str(path),
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=tmp, env=env, stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 90
            while True:
                if process.poll() is not None or time.monotonic() > deadline:
                    log.seek(0)
                    raise RuntimeError("LiteLLM did not start:\n" + log.read()[-4000:])
                try:
                    with urlopen(f"http://127.0.0.1:{port}/health/liveliness", timeout=2):
                        break
                except OSError:
                    time.sleep(0.25)
            yield port, provider
        finally:
            process.terminate()
            process.wait(timeout=15)
            log.close()
            provider.shutdown()


def call(port, path, body):
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {MASTER_KEY}",
               "x-api-key": MASTER_KEY, "anthropic-version": "2023-06-01"}
    request = Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode(), headers=headers)
    try:
        response = urlopen(request, timeout=30)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, response.read()


ROUTES = {
    "chat": ("/v1/chat/completions", lambda text: {"model": "demo", "messages": [{"role": "user", "content": text}]}),
    "messages": ("/v1/messages", lambda text: {
        "model": "demo", "max_tokens": 16, "messages": [{"role": "user", "content": text}]}),
    "responses": ("/v1/responses", lambda text: {"model": "demo", "input": text}),
}


def adjacent(route, last):
    body = json.loads(transcript("anthropic" if route == "messages" else route, "DEMO-"))
    body["model"] = "demo"
    if route == "chat":
        calls = body["messages"][1]["tool_calls"]
        calls.append(dict(calls[0], id="call2"))
        body["messages"].append({"role": "tool", "tool_call_id": "call2", "content": last})
    elif route == "messages":
        blocks = body["messages"][1]["content"]
        blocks.append(dict(blocks[0], id="call2"))
        body["messages"][-1]["content"].append({"type": "tool_result", "tool_use_id": "call2", "content": last})
    else:
        body["input"].insert(2, dict(body["input"][1], call_id="call2"))
        body["input"].append({"type": "function_call_output", "call_id": "call2", "output": last})
    return body


class AdjacentMode(unittest.TestCase):
    def test_original_groups_only(self):
        from streamredact_adapter.litellm import _result_sources, _runs

        def _result_groups(data):
            for source in _result_sources(data):
                yield from _runs(*source)

        for route in ROUTES:
            data = adjacent(route, "123456")
            self.assertEqual(list(_result_groups(data)), ["DEMO-123456"])
            if route == "messages":
                data["messages"][-1]["content"].insert(-1, {"type": "text", "text": ""})
            else:
                items = data["messages" if route == "chat" else "input"]
                items.insert(-1, {"role": "user", "content": ""})
            self.assertEqual(list(_result_groups(data)), [])
        self.assertEqual(list(_result_groups({"messages": [
            {"role": "tool", "content": [{"type": "text", "text": "DEMO-"},
                                         {"type": "text", "text": "123456"}]}]})), ["DEMO-123456"])
        with self.assertRaises(ValueError):
            list(_result_groups({"input": [{"type": "function_call_output", "output": []}]}))

    def test_joined_json_result(self):
        from streamredact_adapter.findings import unified_rules
        from streamredact_adapter.litellm import _result_rule

        rules, _, _ = unified_rules({"dlp_patterns": ["DEMO-[0-9]{6}"]})

        parts = [{"type": "text", "text": text} for text in ('{"note":"DEMO-', r'12345\u0036"}')]
        data = {"messages": [{"role": "tool", "content": parts}]}
        self.assertIsNone(_result_rule(rules, data, join=False))
        self.assertIsNotNone(_result_rule(rules, data, join=True))

    def test_result_field_boundaries_and_fallback(self):
        from streamredact_adapter.findings import unified_rules
        from streamredact_adapter.litellm import _result_rule

        rules, _, _ = unified_rules({"dlp_patterns": ["secret", "raw.{3}only"]})
        for text, expected in [
            ('{"raw":"only"}', None),
            ('{"se":"cret"}', None),
            (r'{"secr\u0065t":"public"}', "pattern/0"),
            ('{"note":"secret"}', "pattern/0"),
            ('{"log":"' + "x" * 65536 + r"\n" * 40 + '","note":"secret"}', "pattern/0"),
        ]:
            data = {"messages": [{"role": "tool", "content": text}]}
            self.assertEqual(_result_rule(rules, data, join=False), expected)

    def test_three_route_tool_boundaries(self):
        with proxy({"dlp_join_tool_results": True, "dlp_patterns": ["DEMO-[0-9]{6}"]}) as (port, provider):
            for route, (path, _) in ROUTES.items():
                for stream in (False, True):
                    with self.subTest(route=route, stream=stream):
                        before = provider.snapshot()
                        status, reply = call(port, path, adjacent(route, "123456") | {"stream": stream})
                        self.assertEqual(status, 400, reply[:250])
                        self.assertIn(b"pattern/0", reply)
                        self.assertEqual(provider.snapshot(), before)
                        status, reply = call(port, path, adjacent(route, "12345") | {"stream": stream})
                        self.assertEqual(status, 200, reply[:250])
                        self.assertEqual(provider.snapshot()[2], before[2] + 1)


def tool_arguments(route, reply, stream):
    if not stream:
        data = json.loads(reply)
        if route == "messages":
            tool = next(c for c in data["content"] if c["type"] == "tool_use")
            args = tool["input"]
        else:
            tool = (data["choices"][0]["message"]["tool_calls"][0]["function"]
                    if route == "chat" else data["output"][0])
            args = json.loads(tool["arguments"])
        if tool["name"] != "lookup":
            raise AssertionError("function name changed")
        return args
    terminal = {"chat": b"data: [DONE]", "messages": b"message_stop", "responses": b"response.completed"}
    if terminal[route] not in reply:
        raise AssertionError("tool stream missing terminal event")
    events = [json.loads(line[6:]) for line in reply.splitlines() if line.startswith(b"data: {")]
    if route == "chat":
        tools = [t["function"] for e in events for c in e.get("choices", [])
                 for t in c["delta"].get("tool_calls") or []]
        names = [t["name"] for t in tools if t.get("name")]
        parts = [t.get("arguments") or "" for t in tools]
    elif route == "messages":
        names = [e["content_block"]["name"] for e in events if e.get("type") == "content_block_start"
                 and e["content_block"]["type"] == "tool_use"]
        parts = [e["delta"]["partial_json"] for e in events if e.get("type") == "content_block_delta"
                 and e["delta"]["type"] == "input_json_delta"]
    else:
        names = [e["item"]["name"] for e in events if e.get("type") == "response.output_item.added"
                 and e["item"]["type"] == "function_call"]
        parts = [e["delta"] for e in events if e.get("type") == "response.function_call_arguments.delta"]
    if names != ["lookup"]:
        raise AssertionError(f"unexpected function names {names}")
    return json.loads("".join(parts))


class ToolCases:
    def test_plain_and_structured_result_text(self):
        for route, (path, _) in ROUTES.items():
            text = "before PROJECT-ORION after"
            kind = "input_text" if route == "responses" else "text"
            for payload in (text, [{"type": kind, "text": text}]):
                for stream in (False, True):
                    data = json.loads(transcript("anthropic" if route == "messages" else route, payload))
                    data.update(model="demo", stream=stream)
                    with self.subTest(route=route, stream=stream, payload=payload):
                        before = self.provider.snapshot()
                        status, reply = call(self.port, path, data)
                        if self.mask_results:
                            self.assertEqual(status, 200, reply[:250])
                            self.assertEqual(self.provider.snapshot()[2], before[2] + 1)
                            sent = json.dumps(self.provider.bodies[-1][1])
                            self.assertNotIn("PROJECT-ORION", sent)
                            self.assertIn("before [REDACTED:pattern/0] after", sent)
                        else:
                            self.assertEqual(self.provider.snapshot(), before)
                            self.assertEqual(status, 400, reply[:250])

    def test_decoded_tool_result(self):
        for route, (path, _) in ROUTES.items():
            for stream in (False, True):
                for allowed, text in [
                    (True, r'{"note":"PROJECT-ORIO\u0058"}'),
                    (False, r'{"note":"PROJECT-ORIO\u004e"}'),
                    (True, '{"log":"' + r"row\tdata\n" * 512 + r'PROJECT-ORIO\u0058"}'),
                    (False, '{"log":"' + r"row\tdata\n" * 512 + r'PROJECT-ORIO\u004e"}'),
                    (True, '{"s":"' + r"\ud55C\uAE00\uD83D\uDE03" * 128 + r'PROJECT-ORIO\u0058"}'),
                    (False, '{"s":"' + r"\ud55C\uAE00\uD83D\uDE03" * 128 + r'PROJECT-ORIO\u004e"}'),
                    (True, r'[{"text":"public"},{"text":"PROJECT-ORIO\u0058"}]'),
                    (False, r'[{"text":"public"},{"text":"PROJECT-ORIO\u004e"}]'),
                    (False, r'{"rows":[{"id":"public","\u0069d":"other"}]}'),
                    (False, r'"PROJECT-ORIO\u004e"'),
                    (False, r'[{"PROJECT-ORIO\u004e":0}]'),
                    (False, r'{"note":"ok","note":"ok"}'),
                ]:
                    data = json.loads(transcript("anthropic" if route == "messages" else route, text))
                    data.update(model="demo", stream=stream)
                    with self.subTest(route=route, stream=stream, text=text):
                        before = self.provider.snapshot()
                        status, reply = call(self.port, path, data)
                        if allowed:
                            self.assertEqual(status, 200, reply[:250])
                            self.assertEqual(self.provider.snapshot()[2], before[2] + 1)
                        else:
                            self.assertEqual(self.provider.snapshot(), before)
                            self.assertEqual(status, 400, reply[:250])

    def test_large_nested_result(self):
        prefix = '{"count":2,"rows":[{"note":"' + "x" * (1 << 20) + '"},{"note":"PROJECT-ORIO'
        for stream in (False, True):
            for allowed, end in [(True, r'\u0058"}]}'), (False, r'\u004e"}]}')]:
                data = json.loads(transcript("responses", prefix + end))
                data.update(model="demo", stream=stream)
                with self.subTest(stream=stream, allowed=allowed):
                    before = self.provider.snapshot()
                    status, reply = call(self.port, ROUTES["responses"][0], data)
                    if allowed:
                        self.assertEqual(status, 200, reply[:250])
                        self.assertEqual(self.provider.snapshot()[2], before[2] + 1)
                        self.assertGreater(self.provider.snapshot()[1] - before[1], 1 << 20)
                    else:
                        self.assertEqual(self.provider.snapshot(), before)
                        self.assertEqual(status, 400, reply[:250])
                        self.assertIn(b"pattern/0", reply)

    def test_result_without_user_text(self):
        for route, (path, _) in ROUTES.items():
            for stream in (False, True):
                text = r'{"note":"PROJECT-ORIO\u004e"}'
                data = json.loads(transcript("anthropic" if route == "messages" else route, text))
                data.get("input", data.get("messages")).pop(0)
                data.update(model="demo", stream=stream)
                with self.subTest(route=route, stream=stream):
                    before = self.provider.snapshot()
                    status, reply = call(self.port, path, data)
                    self.assertEqual(self.provider.snapshot(), before)
                    self.assertEqual(status, 400, reply[:250])
                    self.assertIn(b"pattern/0", reply)

    def test_decoded_tool_argument(self):
        for route in ROUTES:
            data = json.loads(transcript("anthropic" if route == "messages" else route))
            data["model"] = "demo"
            for stream in (False, True):
                data["stream"] = stream
                for allowed, args in [
                    (True, r'{"note":"PROJECT-ORIO\u0058"}'),
                    (False, r'{"note":"PROJECT-ORIO\u004e"}'),
                    (False, r'{"rows":[{"PROJECT-ORIO\u004e":1}]}'),
                ]:
                    if route == "chat":
                        data["messages"][1]["tool_calls"][0]["function"]["arguments"] = args
                    elif route == "responses":
                        data["input"][1]["arguments"] = args
                    else:
                        data["messages"][1]["content"][0]["input"] = json.loads(args)
                    with self.subTest(route=route, stream=stream, allowed=allowed, args=args):
                        before = self.provider.snapshot()
                        status, reply = call(self.port, ROUTES[route][0], data)
                        if allowed:
                            self.assertEqual(status, 200, reply[:300])
                            self.assertEqual(self.provider.snapshot()[2], before[2] + 1)
                        else:
                            self.assertEqual(self.provider.snapshot(), before)
                            self.assertEqual(status, 400, reply[:300])
                            self.assertIn(b"pattern/0", reply)

    def test_tool_reply(self):
        for route, (path, body) in ROUTES.items():
            for stream in (False, True):
                for denied, suffix in [(False, "58"), (True, "4e")]:
                    with self.subTest(route=route, stream=stream, denied=denied):
                        self.provider.reply = {"arguments": r'{"note":"PROJECT-ORIO\u00' + suffix + '","trace":"held-tail"}'}
                        before = self.provider.snapshot()
                        status, reply = call(self.port, path, body("hello") | {"stream": stream})
                        self.assertEqual(self.provider.snapshot()[2], before[2] + 1)
                        if denied:
                            self.assertNotIn(b"PROJECT-", reply)
                            self.assertNotIn(b"lookup", reply)
                            self.assertNotIn(b"held-tail", reply)
                            self.assertIn(b"pattern/0", reply)
                        else:
                            self.assertEqual(status, 200, reply[:240])
                            self.assertEqual(tool_arguments(route, reply, stream),
                                             {"note": "PROJECT-ORIOX", "trace": "held-tail"})


class BlockMode(ToolCases, unittest.TestCase):
    mask_results = False

    @classmethod
    def setUpClass(cls):
        context = proxy({"dlp_presets": ["secrets", "pii-kr"], "dlp_patterns": [r"\bPROJECT-ORION\b"]})
        cls.port, cls.provider = context.__enter__()
        cls.addClassCleanup(context.__exit__, None, None, None)

    def setUp(self):
        self.provider.reply = "ok"

    def test_requests_on_every_route_are_blocked_before_the_provider(self):
        for route, (path, body) in ROUTES.items():
            for text, rule in ((f"deploy with {AWS}", "secrets/aws-access-key-id"),
                               ("ship project-orion today", "pattern/0")):
                with self.subTest(route=route, rule=rule):
                    before = self.provider.snapshot()
                    status, reply = call(self.port, path, body(text))
                    self.assertEqual(status, 400, reply[:600])
                    self.assertIn(rule.encode(), reply)
                    self.assertNotIn(AWS.encode(), reply)
                    self.assertEqual(self.provider.snapshot(), before)

    def test_tool_only_history(self):
        for route in ("chat", "responses"):
            data = json.loads(transcript(route))
            data["model"] = "demo"
            key = "messages" if route == "chat" else "input"
            data[key] = [data[key][1]]
            item = data[key][0]
            function = item["tool_calls"][0]["function"] if route == "chat" else item
            function["arguments"] = r'{"note":"PROJECT-ORIO\u004e"}'
            with self.subTest(route=route):
                before = self.provider.snapshot()
                status, reply = call(self.port, ROUTES[route][0], data)
                self.assertEqual(self.provider.snapshot(), before)
                self.assertEqual(status, 400, reply[:300])
                self.assertIn(b"pattern/0", reply)

    def test_invalid_chat_arguments_never_dispatched(self):
        data = json.loads(transcript("chat"))
        data["model"] = "demo"
        function = data["messages"][1]["tool_calls"][0]["function"]
        for value in ('{"note":', '{"note":"a","note":"b"}', '["note"]'):
            with self.subTest(value=value):
                function["arguments"] = value
                before = self.provider.snapshot()
                status, reply = call(self.port, ROUTES["chat"][0], data)
                self.assertEqual(self.provider.snapshot(), before)
                self.assertEqual(status, 400, reply[:300])
                self.assertIn(b"Unsupported DLP tool call", reply)

    def test_large_chat_tool_argument(self):
        data = json.loads(transcript("chat"))
        data["model"] = "demo"
        function = data["messages"][1]["tool_calls"][0]["function"]
        prefix = "x" * ((1 << 20) - len('{"note":" PROJECT-ORION"}')) + " "
        for stream in (False, True):
            data["stream"] = stream
            for allowed in (True, False):
                marker = "PROJECT-ORIOX" if allowed else "PROJECT-ORION"
                function["arguments"] = json.dumps({"note": prefix + marker}, separators=(",", ":"))
                with self.subTest(stream=stream, allowed=allowed):
                    before = self.provider.snapshot()
                    status, reply = call(self.port, ROUTES["chat"][0], data)
                    if allowed:
                        self.assertEqual(status, 200, reply[:300])
                        self.assertEqual(self.provider.snapshot()[2], before[2] + 1)
                        self.assertGreater(self.provider.snapshot()[1] - before[1], 1 << 20)
                    else:
                        self.assertEqual(status, 400, reply[:300])
                        self.assertIn(b"pattern/0", reply)
                        self.assertEqual(self.provider.snapshot(), before)

    def test_clean_requests_reach_the_provider_on_every_route(self):
        for route, (path, body) in ROUTES.items():
            with self.subTest(route=route):
                before = self.provider.snapshot()
                status, reply = call(self.port, path, body("summarize the release notes"))
                self.assertEqual(status, 200, reply[:600])
                connections, received, posts = self.provider.snapshot()
                self.assertGreater(connections, before[0])
                self.assertGreater(received, before[1])
                self.assertEqual(posts, before[2] + 1)

    def test_provider_replies_with_protected_data_do_not_reach_the_client(self):
        self.provider.reply = f"the customer card is {CARD}"
        for route, (path, body) in ROUTES.items():
            with self.subTest(route=route):
                status, reply = call(self.port, path, body("hello"))
                self.assertNotEqual(status, 200, reply[:600])
                self.assertIn(b"pii-kr/payment-card", reply)
                self.assertNotIn(CARD.encode(), reply)

    def test_streamed_replies_are_withheld_until_the_verdict(self):
        for route, (path, body) in ROUTES.items():
            with self.subTest(route=route):
                self.provider.reply = AWS
                status, reply = call(self.port, path, body("hello") | {"stream": True})
                self.assertIn(b"secrets/aws-access-key-id", reply)
                for part in (AWS[:len(AWS)//2], AWS[len(AWS)//2:]):
                    self.assertNotIn(part.encode(), reply)

                self.provider.reply = "plain words only"
                status, reply = call(self.port, path, body("hello") | {"stream": True})
                self.assertEqual(status, 200, reply[:600])
                events = [json.loads(line[6:]) for line in reply.splitlines() if line.startswith(b"data: {")]
                if route == "chat":
                    parts = [c["delta"].get("content", "") for e in events for c in e.get("choices", [])]
                    self.assertIn(b"data: [DONE]", reply)
                elif route == "messages":
                    parts = [e["delta"]["text"] for e in events if e.get("type") == "content_block_delta"]
                    self.assertIn(b"message_stop", reply)
                else:
                    parts = [e["delta"] for e in events if e.get("type") == "response.output_text.delta"]
                    self.assertIn(b"response.completed", reply)
                self.assertEqual("".join(parts), self.provider.reply)


class MaskMode(ToolCases, unittest.TestCase):
    mask_results = True

    @classmethod
    def setUpClass(cls):
        context = proxy({"dlp_presets": ["secrets"], "dlp_patterns": [r"\bPROJECT-ORION\b"], "dlp_action": "mask"})
        cls.port, cls.provider = context.__enter__()
        cls.addClassCleanup(context.__exit__, None, None, None)

    def setUp(self):
        self.provider.reply = "ok"

    def test_requests_are_masked_and_replies_are_still_blocked(self):
        port, provider = self.port, self.provider
        path, body = ROUTES["chat"]
        status, reply = call(port, path, body(f"rotate {AWS} tonight"))
        self.assertEqual(status, 200, reply[:600])
        sent = json.dumps(provider.bodies[-1][1])
        self.assertNotIn(AWS, sent)
        self.assertIn("[REDACTED:secrets/aws-access-key-id]", sent)
        self.assertIn("rotate", sent)
        provider.reply = f"your key is {AWS}"
        for stream in (False, True):
            with self.subTest(stream=stream):
                status, reply = call(port, path, body("hello") | {"stream": stream})
                self.assertIn(b"secrets/aws-access-key-id", reply)
                self.assertNotIn(AWS[:10].encode(), reply)
                self.assertNotIn(AWS[10:].encode(), reply)


if __name__ == "__main__":
    unittest.main()
