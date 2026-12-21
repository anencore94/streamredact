"""Exercise SDK client middleware against a real Streamable HTTP tool service."""
import asyncio
import socket
import threading
import time
import unittest
from contextlib import contextmanager

import uvicorn
from mcp import Client
from mcp.server.mcpserver import MCPServer
from streamredact_adapter.interceptors import Interceptors


@contextmanager
def service():
    server = MCPServer("reader")
    calls = []
    posts = []

    @server.tool()
    def read(path: str) -> str:
        """Read a synthetic file."""
        calls.append(path)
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
