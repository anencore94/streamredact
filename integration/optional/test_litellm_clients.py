"""Official SDKs against the local proxy and a counting synthetic provider."""
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

import anthropic
import httpx
import httpx2
import openai

from streamredact_adapter.messages import MessageNotCompleted, completed_tool_message, completed_tool_message_async
from streamredact_adapter.responses import ResponseNotCompleted, completed_response, completed_response_async
# Import only the loopback fixtures from the checkout. The adapter comes
# from the installed wheel, including when the test runs with python -I.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_litellm_unified import MASTER_KEY, proxy, transcript  # noqa: E402


class MCPDiscovery(unittest.IsolatedAsyncioTestCase):
    async def test_argument_types_and_strict_fallback(self):
        from mcp.types import CallToolResult, TextContent
        from streamredact_adapter.litellm_mcp import LiteLLMTools
        from streamredact_native.streamredact_native import _tool_scalar_object

        calls = []

        class Session:
            async def call_tool(self, name, arguments):
                calls.append(arguments)
                return CallToolResult(content=[TextContent(type="text", text="ok")])

        guard = LiteLLMTools([r"DEMO-[0-9]{6}"])

        async def dispatch(raw):
            return await guard.call_openai_tool(Session(), {
                "type": "function", "function": {"name": "read", "arguments": raw},
            })

        for token in ("-0.0", "0E-8", "-0e99", "1.25E+3", "0.5", "5e-324", "-1e-500",
                      "1.7976931348623157e308", "0.123456789012345678901234567890"):
            raw = '{"x":' + token + ',"note":"ok","y":' + token + '}'
            expected = json.dumps(json.loads(raw))
            self.assertEqual(json.dumps(_tool_scalar_object(raw)), expected)
            await dispatch(raw)
            self.assertEqual(json.dumps(calls[-1]), expected)

        before = len(calls)
        restricted = LiteLLMTools([r"1234\.5"])
        with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
            await restricted.call_openai_tool(Session(), {
                "type": "function", "function": {"name": "read", "arguments": '{"x":1.2345e3}'},
            })
        for invalid in ("1.", "01.2", "1e+", "1.e1", "1e2e3", ".5", "-1e999", "1.0_0"):
            raw = '{"x":' + invalid + '}'
            self.assertIsNone(_tool_scalar_object(raw))
            with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
                await dispatch(raw)
        self.assertEqual(len(calls), before)

        # Keys repeat across sibling scopes. Nested metadata retains insertion
        # order, types, signed zero and escaped text after conversion.
        for obj in ({"k": {"k": "🙂", "b": True}, "other": {"k": None, "b": -0.0}},
                    {"note": "x" * (1 << 20), "config": {"include": True, "filters": {"id": {"v": 1}}}},
                    {"empty": {}, "a": {"x": 1}, "x": 2}):
            raw = json.dumps(obj)
            self.assertEqual(json.dumps(_tool_scalar_object(raw)), raw)
            await dispatch(raw)
            self.assertEqual(json.dumps(calls[-1]), raw)
        for obj in ({"a": {"b": {"c": {"d": {}}}}},
                    {str(k): {str(j): j for j in range(16)} for k in range(16)}):
            raw = json.dumps(obj)
            self.assertIsNone(_tool_scalar_object(raw))
            await dispatch(raw)
            self.assertEqual(calls[-1], obj)
        before = len(calls)
        for raw in (r'{"config":{"id":"DEMO-12345\u0036"}}', r'{"config":{"DEMO-12345\u0036":false}}',
                    r'{"config":{"id":0,"\u0069d":1}}', r'{"config":{"v":1e999}}',
                    r'{"config":{"v":1},"config":{}}', r'{"config":{"a":true,}}'):
            with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
                await dispatch(raw)
        self.assertEqual(len(calls), before)

        for count in (0, 1, 16, 17):
            obj = {f"k{j}": "🙂\0\n한\\\"" * (j + 1) for j in range(count)}
            raw = json.dumps(obj)
            self.assertEqual(_tool_scalar_object(raw), obj if count <= 16 else None)
            await dispatch(raw)
            self.assertEqual(list(calls[-1].items()), list(obj.items()))

        for raw in (r'{"k":"first","count":1}', r'{"x":true,"v":false,"y":null,"b":"true"}',
                    r'{"k":-0,"a":-999999999999999999,"\u0078":999999999999999999}',
                    json.dumps({"n": -9, "k": "x" * (1 << 20), "rich": True, "end": None})):
            expected = json.dumps(json.loads(raw))
            self.assertEqual(json.dumps(_tool_scalar_object(raw)), expected)
            await dispatch(raw)
            self.assertEqual(json.dumps(calls[-1]), expected)

        for raw in (r'{"k":["1",2,false,null],"x":"ok"}', r'{"k":{"s":[]},"z":"0"}',
                    r'{"n":9999999999999999999}', r'{"k":0.1234567890123456789012345678901}'):
            self.assertIsNone(_tool_scalar_object(raw))
            await dispatch(raw)
            self.assertEqual(json.dumps(calls[-1]), json.dumps(json.loads(raw)))

        before = len(calls)
        # Numeric fields are inspected in their decoded form, including -0.
        zero = LiteLLMTools(["0"])
        with self.assertRaisesRegex(ValueError, "restricted field"):
            zero.tools.check(_tool_scalar_object('{"n":-0}'))
        with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
            await zero.call_openai_tool(Session(), {
                "type": "function", "function": {"name": "read", "arguments": '{"n":-0}'},
            })
        for raw in (r'{"a":"x","\u0061":"y"}', '{"k":"\x01"}', r'{"a":"ok"}[]',
                    r'{"a":"\ud800"}', r'{"a":"bad\q"}', r'{"a":"x",}', r'{"a":-01}',
                    r'{"n":null,"\u006e":true}', r'{"n":true0}', r'{"a":01}'):
            self.assertIsNone(_tool_scalar_object(raw))
            with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
                await dispatch(raw)
        repeated = r"DEMO-12345\u0058 " * 65536
        raw = '{"note":"' + repeated + '"}'
        await dispatch(raw)
        self.assertEqual(calls[-1], json.loads(raw))
        self.assertEqual(len(calls), before + 1)
        before = len(calls)
        for suffix in (r"DEMO-12345\u0036", r"\ud800", r"\q", "\x1f"):
            with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
                await dispatch('{"note":"' + repeated + suffix + '"}')
        self.assertEqual(len(calls), before)
        for prefix in ("x" * (1 << 20), " " * (1 << 20)):
            with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
                await dispatch('{"k":"' + prefix + r'DEMO-12345\u0036"}')
        embedded = " " * (1 << 20) + r'{"value":"DEMO-12345\u0036"}'
        with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
            await dispatch(json.dumps({"k": embedded}))
        self.assertEqual(len(calls), before)

    async def test_argument_handoff_and_prefix_boundary(self):
        from streamredact_adapter.litellm_mcp import LiteLLMTools

        guard = LiteLLMTools([r"\bDEMO-123456\b"])
        scanner = guard.tools.policy.scanner
        for size in (32767, 32768, 32769, 1 << 20):
            for end in (255, 256, 257):
                head = " " * (end - len("DEMO-123456")) + "DEMO-123456"
                for neighbor, blocked in (("x", False), ("_", False), ("!", True), ("한", True)):
                    raw = (head + neighbor).ljust(size)
                    self.assertEqual(scanner._blocked_tool_input(raw, False), blocked)
            for tag, blocked in ((r"DEMO-12345\u0036", True), (r"DEMO-12345\u0058", False)):
                raw = (r'{"note":"\uD55C ' + tag + '"}').ljust(size)
                if blocked:
                    with self.assertRaises(ValueError):
                        scanner._inspect_tool_object(raw)
                else:
                    decoded, pending = scanner._inspect_tool_object(raw)
                    self.assertEqual(decoded, json.loads(raw))
                    self.assertEqual(pending, [])

    async def test_wide_tool_input_preserves_checked_fields(self):
        from mcp.types import CallToolResult, TextContent
        from streamredact_adapter.agent import _audit_context
        from streamredact_adapter.litellm_mcp import LiteLLMTools

        calls = []

        class Session:
            async def call_tool(self, name, arguments):
                calls.append(arguments)
                return CallToolResult(content=[TextContent(type="text", text="ok")])

        guard = LiteLLMTools([r"DEMO-[0-9]{6}", r"1234\.5", "restricted-name"])

        async def send(raw, name="read"):
            return await guard.call_openai_tool(Session(), {
                "type": "function", "function": {"name": name, "arguments": raw},
            })

        # Every possible interior cut of a multibyte UTF-8 scalar, multiple
        # chunks and NUL. Compare both key order and values with json.loads.
        for ch in ("é", "한", "🙂"):
            for cut in range(1, len(ch.encode())):
                text = "x" * ((256 << 10) - cut) + ch + "z" * (256 << 10) + ch + "\0"
                raw = json.dumps({"note": text, "meta": {"x": -0.0, "ok": True}})
                await send(raw)
                self.assertEqual(json.dumps(calls[-1]), raw)

        prefix = r'{"note":"' + r"r\uD83D\uDE00\t\uD55C|" * 2048
        clean = prefix + r'","meta":{"x":-0.0,"id":"near"}}'
        decoded, pending = guard.tools.policy.scanner._inspect_tool_object(clean)
        self.assertEqual(decoded, json.loads(clean))
        self.assertEqual(pending, [-0.0])
        await send(clean)
        self.assertEqual(calls[-1], decoded)
        before = len(calls)
        for tail in (
            r'DEMO-12345\u0036"}', r'","meta":{"DEMO-12345\u0036":true}}',
            r'","v":"{\"id\":\"DEMO-12345\\u0036\"}"}',
            r'","{\"id\":\"DEMO-12345\\u0036\"}":0}',
            r'","n":1.2345e3}', r'","n":1e500}', r'","m":{"v":0,"\u0076":1}}',
            r'","a":["DEMO-12345\u0036"]}', r'\uD800"}', r'\q"}',
        ):
            with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
                await send(prefix + tail)
        with self.assertRaises(PermissionError):
            await send(clean, "restricted-name")
        token = _audit_context.set({})
        try:
            with self.assertRaises(PermissionError):
                await send(prefix + r'DEMO-12345\u0036"}', "restricted-name")
            self.assertEqual(_audit_context.get()["rule_id"], "rule/2")
        finally:
            _audit_context.reset(token)
        # Wide text outside both samples still takes the complete policy path.
        pad = "x" * 5000
        middle = '{"note":"' + pad + r'\uD83D\uDE00' + pad + r'","tag":"DEMO-12345\u0036"}'
        with self.assertRaises(PermissionError):
            await send(middle)

        def custom_check(value):
            if value[1] == decoded:
                raise ValueError("custom check")

        guard.tools.check = custom_check
        with self.assertRaises(PermissionError):
            await send(clean)
        # The comparison view removes punctuation as well as folding width.
        guard = LiteLLMTools([r"DEMO[0-9]{6}"])
        guard.tools.policy.normalize = True
        with self.assertRaises(PermissionError):
            await send(prefix + r'","id":"\uff24EMO-123456"}')
        self.assertEqual(len(calls), before)

    async def test_provisional_escaped_argument_and_audit_order(self):
        from mcp.types import CallToolResult, TextContent
        from streamredact_adapter.agent import _audit_context
        from streamredact_adapter.litellm_mcp import LiteLLMTools

        calls = []

        class Session:
            async def call_tool(self, name, arguments):
                calls.append(arguments)
                return CallToolResult(content=[TextContent(type="text", text="ok")])

        guard = LiteLLMTools([r"\bDEMO-[0-9]{6}\b", "restricted-name"])

        async def send(value, name="read"):
            return await guard.call_openai_tool(Session(), {
                "type": "function", "function": {"name": name, "arguments": value},
            })

        for n in (16372, 32744, 32746, 65536):
            value = '{"k":"' + 'x' * n + r' DEMO-12345\u0036X' + 'y' * 262144 + '"}'
            await send(value)
            self.assertEqual(calls[-1], json.loads(value))
        dense = '{"k":"' + r'DEMO-12345\u0036 ' * 20000 + '"}'
        token = _audit_context.set({})
        try:
            with self.assertRaises(PermissionError):
                await send(dense, "restricted-name")
            self.assertEqual(_audit_context.get()["rule_id"], "rule/1")
        finally:
            _audit_context.reset(token)
        for raw in (dense, '{"k":"' + r'\u0078' * 50000 + r'\q"}',
                    '{"k":"' + 'x' * 262144 + r' DEMO-12345\u0036"}'):
            with self.assertRaises(PermissionError):
                await send(raw)
        self.assertEqual(len(calls), 4)

    async def test_responses_selection_and_routing(self):
        from mcp.types import CallToolResult, TextContent
        from streamredact_adapter.litellm_mcp import LiteLLMTools

        calls = []

        class Session:
            async def call_tool(self, name, arguments):
                calls.append((name, arguments))
                return CallToolResult(content=[TextContent(type="text", text="found DEMO-123456")])

        tools = LiteLLMTools([r"DEMO-[0-9]{6}"])
        item = {"type": "function_call", "name": "lookup", "status": "completed", "id": "fc_1",
                "arguments": '{"path":"ok"}', "call_id": "call_1"}
        other = dict(item, call_id="call_2", id="fc_2", name="write", arguments='{"path":"other"}')

        async def dispatch(output, key="call_1", name="lookup"):
            response = {"object": "response", "status": "completed", "output": output}
            return await tools.call_response_tool(Session(), response, call_id=key, expected_name=name)

        for output, key, name in [
            ([item], "fc_1", "lookup"), ([item], "", "lookup"), ([item], None, "lookup"),
            ([item], "call_1", "write"), ([item, other], "call_2", "lookup"),
            ([item, other, other], "call_1", "lookup"), ([item, None], "call_1", "lookup"),
            ([dict(item, call_id="DEMO-123456")], "DEMO-123456", "lookup"),
        ]:
            with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
                await dispatch(output, key, name)
        for patch in ({"namespace": "other"}, {"async": True}, {"async_": True},
                      {"caller": {"type": "program"}}, {"call_id": None}, {"arguments": {}},
                      {"status": None}, {"name": "other"}, {"arguments": '{"a":1,"a":2}'}):
            with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
                await dispatch([item | patch])
        self.assertEqual(calls, [])
        result = await dispatch([{"type": "reasoning"}, other, item | {"caller": {"type": "direct"}}])
        self.assertEqual(calls, [("lookup", {"path": "ok"})])
        self.assertEqual(result.content[0].text, "found [REDACTED]")

    async def test_message_input_ownership(self):
        from mcp.types import CallToolResult, TextContent
        from streamredact_adapter.litellm_mcp import LiteLLMTools

        tools = LiteLLMTools([r"DEMO-[0-9]{6}"])
        data = {"values": [{"ok": True, "n": -7, "ratio": 0.5, "page": None, "path": "safe"}]}
        calls = []

        class Session:
            async def call_tool(self, name, arguments):
                data["values"][0]["path"] = "DEMO-123456"
                calls.append((name, arguments))
                return CallToolResult(content=[TextContent(type="text", text="ok")])

        async def dispatch(args, key="call", name="lookup"):
            item = {"type": "tool_use", "name": "lookup", "id": "call", "input": args}
            message = {"type": "message", "role": "assistant", "stop_reason": "tool_use",
                       "content": [{"type": "text", "text": "ok"},
                                   {"type": "tool_use", "id": "other", "name": "write", "input": {}}, item]}
            return await tools.call_message_tool(Session(), message, tool_use_id=key, expected_name=name)

        alias = []
        cycle = []
        cycle.append(cycle)
        for args in ({"x": cycle}, {"a": alias, "b": alias}, {1: "ok"}, {"n": float("nan")},
                     {"x": [float("inf")]}, {"a": ("x",)}, {"DEMO-123456": None}, "{}", None):
            with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
                await dispatch(args)
        with self.assertRaises(PermissionError):
            await dispatch(data, "wrong")
        with self.assertRaises(PermissionError):
            await dispatch(data, "other")
        with self.assertRaises(PermissionError):
            await dispatch(data, name="other")
        self.assertEqual(calls, [])
        expected = json.loads(json.dumps(data))
        await dispatch(data)
        self.assertEqual(calls, [("lookup", expected)])
        self.assertNotEqual(expected, data)

    async def test_cancellation_is_not_retried_or_treated_as_a_policy_error(self):
        from streamredact_adapter.litellm_mcp import LiteLLMTools

        calls = []

        class Session:
            async def call_tool(self, name, arguments):
                calls.append((name, arguments))
                raise asyncio.CancelledError

        guard = LiteLLMTools(["DEMO"])
        with self.assertRaises(asyncio.CancelledError):
            await guard.call_openai_tool(Session(), {
                "type": "function", "function": {"name": "lookup", "arguments": '{"id":1}'},
            })
        self.assertEqual(calls, [("lookup", {"id": 1})])

    async def test_catalog_pages_and_denials(self):
        from mcp import Client
        from mcp.server import Server
        from mcp.types import ListToolsResult, Tool
        from streamredact_adapter.litellm_mcp import LiteLLMTools

        guard = LiteLLMTools([r"DEMO-[0-9]{6}"])
        for mode in ("ok", "duplicate", "restricted", "loop"):
            cursors = []

            async def page(ctx, params):
                cursor = params.cursor if params else None
                cursors.append(cursor)
                name = "first" if not cursor or mode == "duplicate" else "second"
                description = "DEMO-123456" if cursor and mode == "restricted" else "safe"
                tool = Tool(name=name, description=description, input_schema={"type": "object"})
                more = "next" if not cursor or mode == "loop" else None
                return ListToolsResult(tools=[tool], next_cursor=more)

            async with Client(Server("catalog", on_list_tools=page)) as client:
                if mode == "ok":
                    catalog = await guard.load_mcp_tools(client)
                    self.assertEqual([item["function"]["name"] for item in catalog], ["first", "second"])
                else:
                    with self.assertRaisesRegex(PermissionError, "^Tool catalog denied$"):
                        await guard.load_mcp_tools(client)
                self.assertEqual(cursors, [None, "next"])
                cursors.clear()
                if mode == "ok":
                    definitions = await guard.load_response_tools(client)
                    self.assertEqual(definitions, [dict(t["function"], type="function") for t in catalog])
                else:
                    with self.assertRaisesRegex(PermissionError, "^Tool catalog denied$"):
                        await guard.load_response_tools(client)
                self.assertEqual(cursors, [None, "next"])

                cursors.clear()
                if mode == "ok":
                    definitions = await guard.load_message_tools(client)
                    self.assertEqual([t["name"] for t in definitions], ["first", "second"])
                else:
                    with self.assertRaisesRegex(PermissionError, "^Tool catalog denied$"):
                        await guard.load_message_tools(client)
                self.assertEqual(cursors, [None, "next"])

class TerminalEvents(unittest.IsolatedAsyncioTestCase):
    async def test_messages_require_a_complete_consistent_tool_turn(self):
        event = SimpleNamespace
        initial = event(type="tool_use", id="call", name="lookup", input={})
        block = event(type="tool_use", id="call", name="lookup", input={"v": [1, None, True]})
        message = event(id="m", type="message", role="assistant", stop_reason="tool_use", content=[block])

        def fragment(text):
            return event(type="content_block_delta", index=0, delta=event(type="input_json_delta", partial_json=text))

        events = [event(type="message_start", message=event(id="m")),
                  event(type="content_block_start", index=0, content_block=initial),
                  fragment('{"v":[1,'), fragment('null,true]}'),
                  event(type="content_block_stop", index=0),
                  event(type="message_delta", delta=event(stop_reason="tool_use")),
                  event(type="message_stop", message=message)]

        async def stream(items):
            for item in items:
                yield item

        self.assertIs(completed_tool_message(events), message)
        self.assertIs(await completed_tool_message_async(stream(events)), message)
        large = {"v": "A" * 262144 + "🙂", "count": -9, "flag": True, "next": None}
        raw = json.dumps(large)
        block.input = large
        for n in (255, 8192):
            parts = []
            for offset in range(0, len(raw), n):
                parts.extend((fragment(raw[offset:offset + n]), event(type="input_json", snapshot={})))
            sequence = events[:2] + parts + events[4:]
            self.assertIs(completed_tool_message(sequence), message)
            self.assertIs(await completed_tool_message_async(stream(sequence)), message)
        for bad in [fragment(raw[:-1]), fragment(raw[:-1] + r',"\u0076":"other"}'),
                    event(type="content_block_delta", index=0, delta=event(type="text_delta")),
                    event(type="content_block_delta", index=1, delta=event(type="input_json_delta", partial_json=raw))]:
            with self.assertRaises(MessageNotCompleted):
                completed_tool_message(events[:2] + [bad] + events[4:])
        block.input = {"v": [1, None, True]}
        cases = [events[:i] for i in range(len(events))]
        cases += [events[1:], events + [events[-1]], events + [event(type="error")],
                  events[:4] + events[5:], events[:5] + events[6:],
                  events[:2] + [event(type="content_block_stop", index=1)] + events[5:]]
        for raw in ('{"v":[1,null,true]', '{"v":[true,null,true]}', '{"v":[1.0,null,true]}',
                    r'{"v":0,"\u0076":[1,null,true]}', '{"v":NaN}', '[]'):
            cases.append(events[:2] + [fragment(raw)] + events[4:])
        for items in cases:
            with self.assertRaises(MessageNotCompleted):
                completed_tool_message(items)
            with self.assertRaises(MessageNotCompleted):
                await completed_tool_message_async(stream(items))

    async def test_incomplete_and_conflicting_streams(self):
        response = SimpleNamespace(status="completed", error=None)
        done = SimpleNamespace(type="response.completed", response=response)
        delta = SimpleNamespace(type="response.output_text.delta", delta="partial")
        failed = SimpleNamespace(type="response.failed")
        invalid = SimpleNamespace(type="response.completed", response=SimpleNamespace(status="failed", error=None))

        async def stream(events):
            for event in events:
                yield event

        for events in ([], [delta], [failed, done], [done, failed], [done, done], [invalid],
                       [SimpleNamespace(type="error")], [SimpleNamespace(type="response.incomplete")]):
            with self.assertRaises(ResponseNotCompleted):
                completed_response(events)
            with self.assertRaises(ResponseNotCompleted):
                await completed_response_async(stream(events))
        self.assertIs(completed_response([delta, done]), response)
        self.assertIs(await completed_response_async(stream([delta, done])), response)


class Clients(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port, cls.provider = cls.enterClassContext(proxy({
            "dlp_patterns": ["DEMO-[0-9]{6}"], "dlp_action": "mask",
        }))
        base = f"http://127.0.0.1:{cls.port}"
        cls.ai = cls.enterClassContext(openai.OpenAI(
            api_key=MASTER_KEY, base_url=base + "/v1", max_retries=0, http_client=httpx.Client(trust_env=False)))
        cls.ant = cls.enterClassContext(anthropic.Anthropic(
            api_key=MASTER_KEY, base_url=base, max_retries=0, http_client=httpx2.Client(trust_env=False)))

    def routes(self):
        for name, create in [("chat", self.ai.chat.completions.create), ("responses", self.ai.responses.create),
                             ("anthropic", self.ant.messages.create)]:
            for stream in (False, True):
                yield name, create, stream

    def request(self, route, stream, text):
        return json.loads(transcript(route, text)) | {"model": "demo", "stream": stream}

    def test_mcp_discovery_and_dispatch(self):
        from litellm.types.utils import ChatCompletionMessageToolCall
        from mcp import Client
        from optional.test_mcp_client import service
        from streamredact_adapter.litellm_mcp import LiteLLMTools

        tools = LiteLLMTools([r"DEMO-[0-9]{6}"])

        def call(arguments):
            return ChatCompletionMessageToolCall(function={"name": "lookup", "arguments": arguments})

        async def exercise():
            with service(tool_name="lookup") as (url, posts, calls):
                async with Client(url) as session:
                    with self.assertRaisesRegex(PermissionError, "^Tool catalog denied$"):
                        await LiteLLMTools(["synthetic file"]).load_mcp_tools(session)
                    catalog = await tools.load_mcp_tools(session)
                    self.assertEqual([item["function"]["name"] for item in catalog], ["lookup"])
                    before = self.provider.snapshot(), list(posts)
                    wide = r'{"path":"' + r"item\uD83D\uDE00|" * 65536
                    records = r"DEMO-12345\u0058 " * 65536
                    prefix = '{"path":"' + records
                    # A clean 1 MiB prefix cannot authorize its suffix. Check
                    # nested scopes and numeric policy after decoding as well.
                    numeric = LiteLLMTools([r"1234\.5"])
                    with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
                        await numeric.call_openai_tool(session, call(prefix + '","config":{"n":1.2345e3}}'))
                    for raw in (
                        wide + r'","meta":{"v":"DEMO-12345\u0036"}}',
                        wide + r'","meta":{"v":1,"\u0076":2}}',
                        wide + r'\uD800"}',
                        prefix + r'DEMO-12345\u0036"}',
                        prefix + r'\q"}',
                        prefix + r'","config":{"id":"DEMO-12345\u0036"}}',
                        prefix + r'","config":{"v":1.5,"\u0076":2}}',
                        '{"path":"' + r'\n' * (1 << 19) + r'DEMO-12345\u0036"}',
                        '{"path":"' + r'\u0078' * 4096 + r'DEMO-12345\u0036"}',
                        '{"path":"' + r'\ud83d\ude03' * 4096 + r'\ud800"}',
                        '{"path":"' + r'\"' * 192 + r'\q"}',
                        r'{"count":2,"path":"DEMO-12345\u0036","debug":false,"next":null}',
                        r'{"path":false,"p\u0061th":null}',
                        '{"path":"' + r'DEMO-12345\u0036 ' * 20000 + '"}',
                        '{"path":"DEMO-12345\\u0036 ' + 'x' * 262144 + '"}',
                        r'{"path":"DEMO-12345\u0036"}',
                        r'{"path":"DEMO-123456","path":"ok"}',
                        r'{"path":"ok","p\u0061th":"ok"}',
                        r'{"path":"{\"a\":\"DEMO-12345\\u0036\"}"}',
                        r'{"path":"\ud800"}', r'{"DEMO-12345\u0036":"ok"}',
                        '{"path":', '[]', '{"path":NaN}', '{"path":1e500}',
                    ):
                        with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
                            await tools.call_openai_tool(session, call(raw))
                    self.assertEqual((self.provider.snapshot(), posts), before)
                    self.assertEqual(calls, [])

                    # Discover through LiteLLM, send the schema to a local proxy
                    # and dispatch the OpenAI SDK's actual function call.
                    self.provider.reply = {"arguments": r'{"path":"secre\u0074"}'}
                    completion = self.ai.chat.completions.create(
                        model="demo", messages=[{"role": "user", "content": "lookup"}], tools=catalog)
                    tool_call = completion.choices[0].message.tool_calls[0]
                    result = await tools.call_openai_tool(session, tool_call)
                    self.assertEqual(calls, ["secret"])
                    self.assertEqual(result.content[0].text, "found [REDACTED]")
                    self.assertEqual(result.structured_content, {"result": "found [REDACTED]"})
                    self.assertNotIn("DEMO-", result.model_dump_json())
                    self.provider.reply = "public"
                    reply = self.ai.chat.completions.create(model="demo", messages=[
                        {"role": "user", "content": "lookup"},
                        {"role": "assistant", "tool_calls": [tool_call.model_dump(exclude_none=True)]},
                        {"role": "tool", "tool_call_id": tool_call.id, "content": result.content[0].text},
                    ])
                    self.assertEqual(reply.choices[0].message.content, "public")
                    sent = json.dumps(self.provider.bodies[-1][1])
                    self.assertIn("found [REDACTED]", sent)
                    self.assertNotIn("DEMO-", sent)

                    for path in ("error", "embedded"):
                        with self.assertRaisesRegex(PermissionError, "^Tool dispatch or result denied$"):
                            await tools.call_openai_tool(session, call(json.dumps({"path": path})))
                    clean = await tools.call_openai_tool(session, call('{"path":"DEMO-12345X"}'))
                    self.assertEqual(clean.content[0].text, "ok")
                    self.assertEqual(calls, ["secret", "error", "embedded", "DEMO-12345X"])

        asyncio.run(exercise())

    def test_mcp_responses_loop(self):
        from mcp import Client
        from optional.test_mcp_client import service
        from streamredact_adapter.litellm_mcp import LiteLLMTools

        tools = LiteLLMTools([r"DEMO-[0-9]{6}"])

        async def exercise():
            with service(tool_name="lookup") as (url, posts, calls):
                async with Client(url) as session:
                    catalog = await tools.load_response_tools(session)
                    self.assertEqual([item["name"] for item in catalog], ["lookup"])
                    for stream in (False, True):
                        self.provider.reply = {"arguments": r'{"path":"secre\u0074"}'}
                        prompt = {"role": "user", "content": "lookup"}
                        response = self.ai.responses.create(model="demo", input=[prompt], tools=catalog, stream=stream)
                        if stream:
                            with response as events:
                                response = completed_response(events)
                        item = response.output[0]
                        wire = response.model_dump(exclude_none=True)
                        call = wire["output"][0]
                        before = self.provider.snapshot(), list(posts), list(calls)
                        for bad in (wire | {"status": "incomplete"}, wire | {"error": {}},
                                    wire | {"incomplete_details": {}}, wire | {"output": [call, call]},
                                    wire | {"output": [call | {"status": "in_progress"}]},
                                    wire | {"output": [call | {"type": "custom_tool_call"}]},
                                    wire | {"output": [call | {"arguments": r'{"path":"DEMO-12345\u0036"}'}]},
                                    wire | {"output": [call | {"arguments": '{"path":'}]}):
                            with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
                                await tools.call_response_tool(
                                    session, bad, call_id=item.call_id, expected_name="lookup")
                        self.assertEqual((self.provider.snapshot(), posts, calls), before)
                        result = await tools.call_response_tool(
                            session, response, call_id=item.call_id, expected_name="lookup")
                        self.assertEqual(calls, before[2] + ["secret"])
                        self.assertEqual(result.content[0].text, "found [REDACTED]")
                        self.provider.reply = "public"
                        output = {"type": "function_call_output", "call_id": item.call_id,
                                  "output": result.content[0].text}
                        reply = self.ai.responses.create(model="demo", input=[prompt, call, output])
                        self.assertEqual(reply.output_text, "public")
                        sent = json.dumps(self.provider.bodies[-1][1])
                        self.assertIn("found [REDACTED]", sent)
                        self.assertNotIn("DEMO-", sent)

        asyncio.run(exercise())

    def test_mcp_messages_loop(self):
        from mcp import Client
        from optional.test_mcp_client import service
        from streamredact_adapter.litellm_mcp import LiteLLMTools

        tools = LiteLLMTools([r"DEMO-[0-9]{6}"])

        async def exercise():
            with service(tool_name="lookup") as (url, posts, calls):
                async with Client(url) as session:
                    catalog = await tools.load_message_tools(session)
                    self.assertEqual([tool["name"] for tool in catalog], ["lookup"])
                    self.assertIn("path", catalog[0]["input_schema"]["properties"])
                    for stream in (False, True):
                        self.provider.reply = {"arguments": r'{"path":"secre\u0074"}'}
                        prompt = {"role": "user", "content": "lookup"}
                        request = dict(model="demo", max_tokens=256, messages=[prompt], tools=catalog)
                        if stream:
                            with self.ant.messages.stream(**request) as events:
                                message = completed_tool_message(events)
                        else:
                            message = self.ant.messages.create(**request)
                        item = next(block for block in message.content if block.type == "tool_use")
                        call = item.model_dump(exclude_none=True)
                        wire = message.model_dump(exclude_none=True)
                        before = self.provider.snapshot(), list(posts), list(calls)
                        for bad in (wire | {"role": "user"}, wire | {"stop_reason": "max_tokens"},
                                    wire | {"content": [call, call]}, wire | {"type": "message_start"},
                                    wire | {"content": [call | {"type": "server_tool_use"}]},
                                    wire | {"content": [call | {"toolset_name": "other"}]},
                                    wire | {"content": [call | {"caller": {"type": "code_execution"}}]},
                                    wire | {"content": [call | {"input": {"path": "DEMO-123456"}}]},
                                    wire | {"content": [call | {"input": {"path": r'{"v":"DEMO-12345\u0036"}'}}]}):
                            with self.assertRaisesRegex(PermissionError, "^Tool request denied$"):
                                await tools.call_message_tool(
                                    session, bad, tool_use_id=item.id, expected_name="lookup")
                        self.assertEqual((self.provider.snapshot(), posts, calls), before)
                        result = await tools.call_message_tool(
                            session, message, tool_use_id=item.id, expected_name="lookup")
                        self.assertEqual(calls, before[2] + ["secret"])
                        self.assertEqual(result.content[0].text, "found [REDACTED]")
                        self.provider.reply = "public"
                        output = {"type": "tool_result", "tool_use_id": item.id, "content": result.content[0].text}
                        reply = self.ant.messages.create(model="demo", max_tokens=256, messages=[
                            prompt, {"role": "assistant", "content": [call]},
                            {"role": "user", "content": [output]},
                        ])
                        self.assertEqual(reply.content[0].text, "public")
                        sent = json.dumps(self.provider.bodies[-1][1])
                        self.assertIn("found [REDACTED]", sent)
                        self.assertNotIn("DEMO-", sent)

        asyncio.run(exercise())

    def test_mcp_rendering_before_responses_dispatch(self):
        from litellm.responses.mcp.litellm_proxy_mcp_handler import LiteLLM_Proxy_MCP_Handler
        from mcp.types import CallToolResult
        from streamredact_adapter.interceptors import Interceptors

        def render(payload):
            return LiteLLM_Proxy_MCP_Handler._parse_mcp_result(CallToolResult.model_validate(payload))

        hooks = Interceptors([r"DEMO [0-9]{6}"], join_text_blocks=True, text_block_separator=" ")

        def forward(payload):
            result = hooks.handle("interceptor/invoke", dict(
                name="streamredact-mask", phase="response", event="tools/call", payload=payload,
            ))
            text = render(result["payload"])
            return self.ai.responses.create(**self.request("responses", False, text))

        self.provider.reply = "public"
        for tail in ("123456", "12345X"):
            payload = {"content": [{"type": "text", "text": t} for t in ("DEMO", tail)]}
            self.assertEqual(render(payload), "DEMO " + tail)
            before = self.provider.snapshot()
            if tail == "123456":
                with self.assertRaises(PermissionError):
                    forward(payload)
                self.assertEqual(self.provider.snapshot(), before)
            else:
                self.assertEqual(forward(payload).output_text, "public")
                self.assertEqual(self.provider.snapshot()[2], before[2] + 1)
                self.assertIn("DEMO 12345X", json.dumps(self.provider.bodies[-1][1]))

    def test_encoded_denial(self):
        for route, create, stream in self.routes():
            with self.subTest(route=route, stream=stream):
                before = self.provider.snapshot()
                with self.assertRaises((openai.BadRequestError, anthropic.BadRequestError)) as caught:
                    create(**self.request(route, stream, r'{"id":"DEMO-12345\u0036"}'))
                self.assertEqual(self.provider.snapshot(), before)
                self.assertIn("pattern/0", str(caught.exception))
                self.assertNotIn("DEMO-", str(caught.exception))

    def test_mask_and_near_miss(self):
        self.provider.reply = "public"
        for route, create, stream in self.routes():
            with self.subTest(route=route, stream=stream):
                before = self.provider.snapshot()
                reply = create(**self.request(route, stream, "DEMO-123456 and DEMO-12345X"))
                if stream:
                    with reply:
                        if route == "responses":
                            text = completed_response(reply).output_text
                        elif route == "chat":
                            choices = [choice for chunk in reply for choice in chunk.choices]
                            self.assertEqual(choices[-1].finish_reason, "stop")
                            text = "".join(c.delta.content or "" for c in choices)
                        else:
                            events = list(reply)
                            self.assertEqual(events[-1].type, "message_stop")
                            text = "".join(e.delta.text for e in events if e.type == "content_block_delta")
                elif route == "responses":
                    text = reply.output_text
                elif route == "chat":
                    text = reply.choices[0].message.content
                else:
                    text = reply.content[0].text
                self.assertEqual(text, "public")
                self.assertEqual(self.provider.snapshot()[2], before[2] + 1)
                sent = json.dumps(self.provider.bodies[-1][1])
                self.assertIn("[REDACTED:pattern/0] and DEMO-12345X", sent)
                self.assertNotIn("DEMO-123456", sent)

    def test_async_responses(self):
        asyncio.run(self.async_responses())

    async def async_responses(self):
        async with openai.AsyncOpenAI(
            api_key=MASTER_KEY, base_url=f"http://127.0.0.1:{self.port}/v1", max_retries=0,
            http_client=httpx.AsyncClient(trust_env=False),
        ) as client:
            for denied in (False, True):
                with self.subTest(denied=denied):
                    self.provider.reply = {"arguments": r'{"id":"DEMO-12345\u00' + ("36" if denied else "58") + '"}'}
                    before = self.provider.snapshot()
                    async with await client.responses.create(model="demo", input="lookup", stream=True) as stream:
                        if denied:
                            with self.assertRaises(ResponseNotCompleted):
                                await completed_response_async(stream)
                        else:
                            response = await completed_response_async(stream)
                            self.assertEqual(response.output[0].name, "lookup")
                            self.assertEqual(json.loads(response.output[0].arguments), {"id": "DEMO-12345X"})
                    self.assertEqual(self.provider.snapshot()[2], before[2] + 1)

    def test_reply_denial(self):
        for route, create, stream in self.routes():
            for tool in (False, True):
                with self.subTest(route=route, stream=stream, tool=tool):
                    self.provider.reply = ({"arguments": r'{"id":"DEMO-12345\u0036","extra":"held-tail"}'}
                                           if tool else "start-private DEMO-654321 end-private")
                    before = self.provider.snapshot()
                    try:
                        reply = create(**self.request(route, stream, "public"))
                    except (openai.BadRequestError, anthropic.BadRequestError) as exc:
                        visible = str(exc)
                    else:
                        self.assertTrue(stream and route == "responses")
                        with reply:
                            events = list(reply)
                        self.assertEqual([e.type for e in events], ["response.failed"])
                        with self.assertRaises(ResponseNotCompleted):
                            completed_response(events)
                        visible = events[0].model_dump_json()
                    self.assertEqual(self.provider.snapshot()[2], before[2] + 1)
                    self.assertIn("pattern/0", visible)
                    for fragment in ("DEMO-", "start-private", "end-private", "lookup", "held-tail"):
                        self.assertNotIn(fragment, visible)


if __name__ == "__main__":
    unittest.main()
