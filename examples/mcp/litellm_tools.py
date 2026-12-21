"""Discover and guard a local MCP tool without a model or API key."""
import asyncio
import os

from mcp import Client
from mcp.server import MCPServer

from streamredact_adapter.litellm_mcp import LiteLLMTools


async def main():
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    os.environ["LITELLM_TELEMETRY"] = "False"
    server = MCPServer("demo")
    executed = []

    @server.tool()
    def lookup(query: str) -> str:
        """Read a synthetic ticket."""
        executed.append(query)
        return "found DEMO-123456"

    guard = LiteLLMTools([r"DEMO-[0-9]{6}"])
    async with Client(server) as session:
        catalog = await guard.load_mcp_tools(session)
        name = catalog[0]["function"]["name"]
        print("Discovered", name)

        async def run(arguments):
            call = {"type": "function", "function": {"name": name, "arguments": arguments}}
            return await guard.call_openai_tool(session, call)

        try:
            await run(r'{"query":"DEMO-12345\u0036"}')
        except PermissionError:
            if executed:
                raise AssertionError("denied call reached the tool")
            print("Denied before execution")
        else:
            raise AssertionError("expected a denial")

        result = await run('{"query":"DEMO-12345X"}')
        if executed != ["DEMO-12345X"] or "DEMO-" in result.model_dump_json():
            raise AssertionError("unexpected execution or unmasked result")
        print(result.content[0].text)

        definitions = await guard.load_response_tools(session)
        if definitions[0]["name"] != name:
            raise AssertionError("unexpected Responses catalog")
        call = {"type": "function_call", "call_id": "call_demo", "name": name,
                "arguments": '{"query":"public"}', "status": "completed"}
        response = {"object": "response", "status": "completed", "output": [call]}
        result = await guard.call_response_tool(
            session, response, call_id="call_demo", expected_name="lookup")
        if executed != ["DEMO-12345X", "public"] or result.content[0].text != "found [REDACTED]":
            raise AssertionError("unexpected Responses dispatch or result")
        print("Responses", call["call_id"], result.content[0].text)

        definitions = await guard.load_message_tools(session)
        if definitions[0]["name"] != name or "input_schema" not in definitions[0]:
            raise AssertionError("unexpected Messages catalog")
        block = {"type": "tool_use", "id": "tool_demo", "name": name, "input": {"query": "ticket"}}
        message = {"type": "message", "role": "assistant", "stop_reason": "tool_use", "content": [block]}
        result = await guard.call_message_tool(
            session, message, tool_use_id="tool_demo", expected_name="lookup")
        if executed != ["DEMO-12345X", "public", "ticket"] or result.content[0].text != "found [REDACTED]":
            raise AssertionError("unexpected Messages dispatch or result")
        print("Messages", block["id"], result.content[0].text)


if __name__ == "__main__":
    asyncio.run(main())
