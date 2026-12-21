"""Exercise SDK client middleware against a real Streamable HTTP tool service."""
import asyncio
import socket
import threading
import time
import unittest
from contextlib import contextmanager

import uvicorn
from mcp import Client, MCPError
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent
from streamredact_adapter.interceptors import Interceptors


@contextmanager
def service(middleware=None, extensions=None, *, tool_name="read"):
    server = MCPServer("reader", middleware=middleware, extensions=extensions)
    calls = []
    posts = []

    @server.tool(name=tool_name)
    def read(path: str) -> str:
        """Read a synthetic file."""
        calls.append(path)
        if path == "statement":
            return "Card 4111 1111 1111 1111"
        if path == "error":
            raise RuntimeError("synthetic failure DEMO-123456")
        if path == "embedded":
            return r'{"note":"DEMO-12345\u0036"}'
        return "found DEMO-123456" if path == "secret" else "ok"

    app = server.streamable_http_app(stateless_http=True, json_response=True)

    async def counted(scope, receive, send):
        if scope.get("method") != "POST":
            return await app(scope, receive, send)
        index = len(posts)
        posts.append(0)

        async def observe():
            event = await receive()
            posts[index] += len(event.get("body", b""))
            return event

        await app(scope, observe, send)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        http = uvicorn.Server(uvicorn.Config(counted, log_level="error", access_log=False))
        worker = threading.Thread(target=http.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while not http.started:
                if not worker.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("MCP startup failed")
                time.sleep(0.02)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}/mcp", posts, calls
        finally:
            http.should_exit = True
            worker.join(timeout=10)
            if worker.is_alive():
                raise RuntimeError("MCP shutdown failed")


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_extension_checks_rendered_view(self):
        from streamredact_adapter.mcp_extension import INVOKE, Envelope, InterceptorExtension

        extension = InterceptorExtension([r"DEMO [0-9]{6}"], join_text_blocks=True, text_block_separator=" ")
        with service(extensions=[extension]) as (url, _, _):
            async with Client(url) as policy:
                parts = [{"type": "text", "text": s} for s in ("DEMO", "123456")]
                with self.assertRaises(MCPError) as denied:
                    await policy.request(INVOKE, Envelope(
                        name="streamredact-mask", phase="response", event="tools/call",
                        payload={"content": parts}))
                self.assertEqual(denied.exception.code, -32000)
                self.assertNotIn("DEMO", str(denied.exception))

    async def test_extension_http(self):
        from streamredact_adapter.mcp_extension import INVOKE, LIST, Envelope, InterceptorExtension

        extension = InterceptorExtension([r"DEMO-[0-9]{6}"], join_text_blocks=True)
        with service(extensions=[extension]) as (url, _, _), service() as (target, posts, calls):
            async with Client(url) as policy, Client(target) as tool:
                self.assertEqual(policy.server_capabilities.extensions[extension.identifier],
                                 {"supportedEvents": ["tools/call"]})
                result = await policy.request(LIST, Envelope(event="tools/call"))
                check, mask = result.interceptors
                self.assertFalse(check["failOpen"] or mask["failOpen"])

                split = [{"type": "text", "text": part} for part in ("DEMO-1", "23456")]
                with self.assertRaises(MCPError) as denied:
                    await policy.request(INVOKE, Envelope(
                        name=mask["name"], phase="response", event="tools/call",
                        payload={"content": split}))
                self.assertEqual(denied.exception.code, -32000)
                self.assertNotIn("DEMO-", str(denied.exception))

                async def dispatch(path):
                    args = {"name": "read", "arguments": {"path": path}}
                    decision = await policy.request(INVOKE, Envelope(
                        name=check["name"], phase="request", event="tools/call",
                        payload={"method": "tools/call", "params": args}))
                    if decision.valid is not True:
                        return None
                    reply = await tool.call_tool(**args)
                    return await policy.request(INVOKE, Envelope(
                        name=mask["name"], phase="response", event="tools/call",
                        payload=reply.model_dump(by_alias=True, exclude_none=True)))

                start = len(posts)
                self.assertIsNone(await dispatch("DEMO-123456"))
                self.assertEqual(posts[start:], [])
                self.assertEqual(calls, [])
                safe = await dispatch("secret")
                self.assertTrue(safe.modified)
                self.assertEqual(safe.payload["content"][0]["text"], "found [REDACTED]")
                self.assertNotIn("DEMO-", safe.model_dump_json())
                with self.assertRaises(MCPError) as error:
                    await dispatch("embedded")
                self.assertIn("Interceptor failed", str(error.exception))
                self.assertNotIn("DEMO-", str(error.exception))

    async def test_server_middleware_protects_unmodified_client(self):
        hooks = Interceptors([r"DEMO-[0-9]{6}"])
        with service([hooks.server_middleware]) as (url, posts, calls):
            async with Client(url) as client:
                self.assertEqual((await client.list_tools()).tools[0].name, "read")
                start = len(posts)
                for path in ("DEMO-123456", r'{"path":"DEMO-12345\u0036"}'):
                    with self.assertRaises(MCPError) as error:
                        await client.call_tool("read", {"path": path})
                    self.assertEqual(error.exception.code, -32000)
                    self.assertNotIn("DEMO", str(error.exception))
                    self.assertEqual(calls, [])
                # The service receives both requests. Only the tool stays idle.
                self.assertEqual(len(posts) - start, 2)
                masked = await client.call_tool("read", {"path": "secret"})
                self.assertEqual(masked.content[0].text, "found [REDACTED]")
                self.assertNotIn("DEMO-", masked.model_dump_json())
                for path in ("error", "embedded"):
                    with self.assertRaises(MCPError) as error:
                        await client.call_tool("read", {"path": path})
                    self.assertEqual(error.exception.code, -32000)
                    self.assertNotIn("DEMO", str(error.exception))
                    self.assertNotIn("synthetic failure", str(error.exception))
                clean = await client.call_tool("read", {"path": "clean"})
                self.assertEqual(clean.content[0].text, "ok")
                self.assertEqual(calls, ["secret", "error", "embedded", "clean"])

    async def test_structured_server_result_and_metadata(self):
        hooks = Interceptors([r"DEMO-[0-9]{6}"])
        server = MCPServer("structured", middleware=[hooks.server_middleware])
        original = CallToolResult(
            content=[TextContent(type="text", text="DEMO-123456")],
            structured_content={"rows": ["ID DEMO-123456", "DEMO-12345x"]},
            meta={"source": "DEMO-123456"},
        )

        @server.tool()
        def report() -> CallToolResult:
            """Return a structured report."""
            return original

        async with Client(server) as client:
            clean = await client.call_tool("report", {})
            self.assertEqual(clean.content[0].text, "[REDACTED]")
            self.assertEqual(clean.structured_content, {"rows": ["ID [REDACTED]", "DEMO-12345x"]})
            self.assertEqual(clean.meta["source"], "[REDACTED]")
            self.assertNotIn("DEMO-123456", clean.model_dump_json())
            self.assertEqual(original.content[0].text, "DEMO-123456")

    async def test_guard_before_http_and_mask_on_return(self):
        hooks = Interceptors([r"DEMO-[0-9]{6}"])
        with service() as (url, posts, calls):
            async with Client(url, middleware=[hooks.middleware]) as client:
                self.assertEqual((await client.list_tools()).tools[0].name, "read")
                self.assertGreater(sum(posts), 0)
                before = list(posts)
                for args in ({"path": "DEMO-123456"}, {"path": "ok", "DEMO-123456": 1}):
                    with self.assertRaisesRegex(PermissionError, "^Tool policy denied$"):
                        await client.call_tool("read", args)
                    self.assertEqual(posts, before)
                    self.assertEqual(calls, [])
                result = await client.call_tool("read", {"path": "secret"})
                self.assertEqual(result.content[0].text, "found [REDACTED]")
                self.assertNotIn("DEMO-123456", result.model_dump_json())
                clean = await client.call_tool("read", {"path": "DEMO-12345x"})
                self.assertEqual(clean.content[0].text, "ok")
                self.assertEqual(calls, ["secret", "DEMO-12345x"])

                start = len(posts)
                results = await asyncio.gather(*(
                    client.call_tool("read", {"path": path})
                    for path in ["secret", "DEMO-123456", "clean"] * 4
                ), return_exceptions=True)
                self.assertEqual(len(posts) - start, 8)
                self.assertEqual(len(calls), 10)
                for index, reply in enumerate(results):
                    if index % 3 == 1:
                        self.assertIsInstance(reply, PermissionError)
                    else:
                        expected = "ok" if index % 3 == 2 else "found [REDACTED]"
                        self.assertEqual(reply.content[0].text, expected)

    async def test_middleware_fails_closed_without_disclosing_errors(self):
        from mcp.client import MCPMessage

        hooks = Interceptors([r"DEMO-[0-9]{6}"])
        message = MCPMessage(method="tools/call", params={"name": "read"}, context=None,
                             is_notification=False)

        async def unsupported(_):
            return {"content": [{"type": "image", "data": "DEMO-123456"}]}

        async def failure(_):
            raise RuntimeError("DEMO-123456")

        for handler, reason in [(unsupported, "Tool result denied"), (failure, "Tool dispatch failed")]:
            with self.assertRaisesRegex(PermissionError, f"^{reason}$"):
                await hooks.middleware(message, handler)


if __name__ == "__main__":
    unittest.main()
