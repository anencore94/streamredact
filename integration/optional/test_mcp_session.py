"""Run two Python SDK clients through the standalone session-aware relay."""
import asyncio
from pathlib import Path
import socket
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.fastmcp import FastMCP
import uvicorn


POLICY = Path(__file__).resolve().parents[2] / "examples/mcp/policy.json"


async def main(binary):
    calls = []
    server = FastMCP("logs")

    @server.tool()
    def logs(q: str) -> str:
        calls.append(q)
        return q + " DEMO-123456"

    recorded = []
    ready = asyncio.Event()
    app = server.streamable_http_app()

    async def record(scope, receive, send):
        if scope["type"] == "http":
            recorded.append((scope["method"], dict(scope["headers"]).get(b"mcp-session-id")))
        async def forward(message):
            await send(message)
            if message["type"] == "lifespan.startup.complete":
                ready.set()

        await app(scope, receive, forward)

    url = "http://127.0.0.1:8787/mcp"
    aliases = []

    async def query(name):
        async with streamable_http_client(url) as (read, write, session_id):
            async with ClientSession(read, write) as client:
                await client.initialize()
                alias = session_id()
                assert alias and len(alias) == 64
                aliases.append(alias)
                tools = await client.list_tools()
                assert tools.tools[0].name == "logs"
                result = await client.call_tool("logs", {"q": name})
                assert result.content[0].text == name + " [REDACTED]"
                assert "DEMO-" not in str(result)
                async with httpx.AsyncClient(trust_env=False) as http:
                    denied = await http.post(url, headers={"Mcp-Session-Id": alias}, json={
                        "jsonrpc": "2.0", "id": 101, "method": "tools/call",
                        "params": {"name": "logs", "arguments": {"q": "DEMO-654321"}}})
                    assert denied.status_code == 403 and not denied.content

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        listener = uvicorn.Server(uvicorn.Config(record, log_level="warning"))
        task = asyncio.create_task(listener.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(30):
                await ready.wait()
                proc = await asyncio.create_subprocess_exec(
                    binary, "-policy", POLICY, "-sessions", "-upstream", f"http://127.0.0.1:{port}/mcp",
                    "-paths", "$.result.content[*].text,$.result.structuredContent.result")
                try:
                    async with httpx.AsyncClient(trust_env=False) as http:
                        while proc.returncode is None:
                            try:
                                assert (await http.get(url)).status_code == 405
                                break
                            except httpx.ConnectError:
                                await asyncio.sleep(0.02)
                    assert proc.returncode is None
                    await asyncio.gather(query("first"), query("second"))
                    assert sorted(calls) == ["first", "second"]
                    deleted = {v for method, v in recorded if method == "DELETE"}
                    assert len(deleted) == len(set(aliases)) == 2 and None not in deleted
                    assert deleted.isdisjoint(a.encode() for a in aliases)
                finally:
                    if proc.returncode is None:
                        proc.terminate()
                    await proc.wait()
        finally:
            listener.should_exit = True
            await task
    print("PASS two distinct SDK sessions, masked calls, denied calls and DELETE")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
