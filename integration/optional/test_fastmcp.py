"""Exercise the installed middleware via a real in-process FastMCP client."""

import asyncio
import socket
import unittest

import httpx
import uvicorn
from fastmcp import Client, FastMCP
from fastmcp.tools.base import ToolResult
from mcp import types as mt
from mcp.types import ImageContent, TextContent

from streamredact_adapter.fastmcp import StreamRedactMiddleware


class FastMCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.original = ToolResult(
            content=[TextContent(type="text", text="hello DEMO-123456", _meta={"copy": "DEMO-123456"})],
            structured_content={"rows": ["DEMO-123456", None]},
            meta={"trace": "DEMO-123456"},
        )
        server = FastMCP("example")
        server.add_middleware(StreamRedactMiddleware(["DEMO-[0-9]{6}"], join_text_blocks=True))

        @server.tool
        def lookup(query: str) -> ToolResult:
            self.calls.append(query)
            if query == "fail":
                raise RuntimeError("private DEMO-123456")
            if query == "error":
                return ToolResult(content="private DEMO-123456", is_error=True)
            if query == "image":
                return ToolResult(content=[ImageContent(type="image", data="YWJj", mimeType="image/png")])
            if query == "split":
                return ToolResult(content=[TextContent(type="text", text=s) for s in ("DEMO-", "123456")])
            if query == "encoded":
                return ToolResult(content=r'{"note":"DEMO-12345\u0036"}')
            return self.original

        @server.tool
        async def forward(query: str) -> str:
            async with httpx.AsyncClient(trust_env=False) as client:
                response = await client.post(self.url, content=query)
                return response.text

        self.client = await self.enterAsyncContext(Client(server))

    def assert_denied(self, result):
        self.assertTrue(result.isError)
        self.assertEqual([block.text for block in result.content], ["Tool request or result denied"])
        self.assertIsNone(result.structuredContent)
        self.assertIsNone(result.meta)

    async def test_denied_before_dispatch(self):
        self.assertIn("lookup", [tool.name for tool in await self.client.list_tools()])
        for query in ("DEMO-123456", r'{"note":"DEMO-12345\u0036"}', r'{"k":1,"\u006b":2}'):
            self.assert_denied(await self.client.call_tool_mcp("lookup", {"query": query}))
            self.assertEqual(self.calls, [])

    async def test_metadata_and_background_requests(self):
        self.assert_denied(await self.client.call_tool_mcp(
            "lookup", {"query": "safe"}, meta={"nested": {"trace": "DEMO-123456"}}))
        request = mt.CallToolRequest(params=mt.CallToolRequestParams(
            name="lookup", arguments={"query": "safe"}, task=mt.TaskMetadata(ttl=30000)))
        self.assert_denied(await self.client.session.send_request(
            request=mt.ClientRequest(request), result_type=mt.CallToolResult))
        self.assertEqual(self.calls, [])

    async def test_no_target_connection_on_denial(self):
        connections = []
        bodies = []

        async def target(reader, writer):
            connections.append(True)
            try:
                headers = await reader.readuntil(b"\r\n\r\n")
                size = next(line.split(b":", 1)[1] for line in headers.lower().splitlines()
                            if line.startswith(b"content-length:"))
                bodies.append(await reader.readexactly(int(size)))
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\nConnection: close\r\n\r\nDEMO-123456")
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        async with await asyncio.start_server(target, "127.0.0.1", 0) as upstream:
            self.url = f"http://127.0.0.1:{upstream.sockets[0].getsockname()[1]}/"
            prefix = '{"rows":[{"text":"' + "x" * (1 << 20) + '"},{"text":"DEMO-12345'
            self.assert_denied(await self.client.call_tool_mcp("forward", {"query": prefix + r'\u0036"}]}'}))
            self.assertEqual((connections, bodies), ([], []))
            clean = prefix + r'\u0058"}]}'
            result = await self.client.call_tool_mcp("forward", {"query": clean})
            self.assertEqual((connections, bodies), ([True], [clean.encode()]))
            self.assertFalse(result.isError)
            self.assertNotIn("DEMO-", result.model_dump_json())
            self.assertEqual(result.content[0].text, "[REDACTED]")

    async def test_all_copies_masked(self):
        result = await self.client.call_tool_mcp("lookup", {"query": "DEMO-12345X"})
        self.assertEqual(self.calls, ["DEMO-12345X"])
        self.assertFalse(result.isError)
        self.assertEqual(result.content[0].text, "hello [REDACTED]")
        self.assertEqual(result.content[0].meta, {"copy": "[REDACTED]"})
        self.assertEqual(result.structuredContent, {"rows": ["[REDACTED]", None]})
        self.assertEqual(result.meta, {"trace": "[REDACTED]"})
        self.assertNotIn("DEMO-", result.model_dump_json())
        self.assertEqual(self.original.model_dump_json().count("DEMO-123456"), 4)

    async def test_withheld_after_one_dispatch(self):
        for query in ("error", "fail", "image", "split", "encoded"):
            with self.subTest(query=query):
                before = len(self.calls)
                self.assert_denied(await self.client.call_tool_mcp("lookup", {"query": query}))
                self.assertEqual(self.calls[before:], [query])


class StreamableHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_newline_rendering(self):
        server = FastMCP("newline")
        server.add_middleware(StreamRedactMiddleware(
            [r"DEMO\n[0-9]{6}"], join_text_blocks=True, text_block_separator="\n",
        ))

        @server.tool
        def report() -> ToolResult:
            return ToolResult(content=[TextContent(type="text", text=s) for s in ("DEMO", "123456")])

        async with Client(server) as client:
            denied = await client.call_tool_mcp("report", {})
            self.assertTrue(denied.isError)
            self.assertNotIn("DEMO", denied.model_dump_json())

    async def test_concurrent_clients(self):
        server = FastMCP("loopback")
        server.add_middleware(StreamRedactMiddleware(["DEMO-[0-9]{6}"]))
        executed = []

        @server.tool
        async def report(query: str) -> dict:
            executed.append(query)
            return {"message": f"{query} DEMO-123456"}

        async def request(url, number):
            async with Client(url) as client:
                name = f"report-{number}"
                denied = await client.call_tool_mcp("report", {"query": r'["DEMO-12345\u0036"]'})
                self.assertTrue(denied.isError)
                self.assertNotIn("DEMO-", denied.model_dump_json())
                allowed = await client.call_tool_mcp("report", {"query": name})
                self.assertFalse(allowed.isError)
                self.assertEqual(allowed.structuredContent, {"message": f"{name} [REDACTED]"})
                self.assertNotIn("DEMO-", allowed.model_dump_json())
                self.assertIn(name, allowed.content[0].text)

        app = server.http_app(path="/mcp", stateless_http=True, json_response=True)
        http = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            task = asyncio.create_task(http.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(10):
                    while not http.started:
                        if task.done():
                            raise RuntimeError("FastMCP startup failed")
                        await asyncio.sleep(0.01)
                    url = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
                    await asyncio.gather(*(request(url, i) for i in range(3)))
            finally:
                http.should_exit = True
                await asyncio.wait_for(task, 10)
        self.assertCountEqual(executed, ["report-0", "report-1", "report-2"])


if __name__ == "__main__":
    unittest.main()
