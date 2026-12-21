"""Run with the checkout's fastmcp extra. No API key or network required."""
import asyncio

from fastmcp import Client, FastMCP

from streamredact_adapter.fastmcp import StreamRedactMiddleware


async def main():
    server = FastMCP("local-demo")
    server.add_middleware(StreamRedactMiddleware([r"DEMO-[0-9]{6}"], join_text_blocks=True))
    calls = []

    @server.tool
    def search(query: str) -> str:
        calls.append(query)
        return "Found record DEMO-123456"

    async with Client(server) as client:
        denied = await client.call_tool_mcp("search", {"query": r'{"id":"DEMO-12345\u0036"}'})
        if not denied.isError or calls:
            raise RuntimeError("Expected denial before dispatch")
        print("Blocked protected input with zero executions.")
        allowed = await client.call_tool_mcp("search", {"query": "public"})
        if allowed.isError or calls != ["public"] or allowed.content[0].text != "Found record [REDACTED]":
            raise RuntimeError("Expected one execution and a masked result")
        print(allowed.content[0].text)


if __name__ == "__main__":
    asyncio.run(main())
