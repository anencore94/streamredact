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

from streamredact_adapter.responses import ResponseNotCompleted, completed_response, completed_response_async
# Import only the loopback fixtures from the checkout. The adapter comes
# from the installed wheel, including when the test runs with python -I.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_litellm_unified import MASTER_KEY, proxy, transcript  # noqa: E402


class TerminalEvents(unittest.IsolatedAsyncioTestCase):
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
