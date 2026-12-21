"""Explicit LiteLLM MCP client helpers for a trusted, already opened SDK session."""

from streamredact_native.streamredact_native import _tool_scalar_object

from .agent import _audit_context, _load_json
from .interceptors import ToolPolicy


class LiteLLMTools:
    """Check OpenAI tool definitions and function calls, then mask MCP results."""

    def __init__(self, patterns, *, text_block_separator=" "):
        self.tools = ToolPolicy(patterns, join_text_blocks=True, text_block_separator=text_block_separator)

    async def load_mcp_tools(self, session):
        """Check the catalog LiteLLM exposes to the model, without changing schemas."""
        from litellm.mcp_client import load_mcp_tools
        from mcp import Client

        # LiteLLM passes ClientSession pagination params. SDK 2.4's high-level
        # Client takes a cursor keyword instead.
        class Pages:
            complete = False

            async def list_tools(self, *, params=None):
                if isinstance(session, Client):
                    page = await session.list_tools(cursor=params.cursor if params else None)
                else:
                    page = await session.list_tools(params=params)
                self.complete = page.next_cursor is None
                return page

        try:
            source = Pages()
            catalog = await load_mcp_tools(source, format="openai")
            # LiteLLM may return a partial catalog after a repeated cursor,
            # listing deadline or page cap. Never publish an ambiguous list.
            names = [item["function"]["name"] for item in catalog]
            if not source.complete or len(set(names)) != len(names):
                raise ValueError
            self.tools.check(catalog)
            return catalog
        except Exception:
            raise PermissionError("Tool catalog denied") from None

    async def call_openai_tool(self, session, tool_call):
        """Dispatch a complete function call at most once. Never retry a denied result."""
        from litellm.mcp_client import call_openai_tool
        from mcp.types import CallToolResult

        try:
            if not isinstance(tool_call, dict):
                tool_call = tool_call.model_dump(mode="python")
            function = tool_call["function"]
            name, raw = function["name"], function["arguments"]
            if (tool_call["type"] != "function" or type(name) is not str or not name.strip()
                    or type(raw) is not str):
                raise ValueError
            # LiteLLM can coerce malformed or non-object arguments to {}.
            # Validate before conversion and send the inspected private object.
            # Keep audit rule ordering on the full path. A streaming hit
            # is final, but a miss must still validate every argument.
            probe = len(raw) >= 256 * 1024 and raw.isascii() and _audit_context.get() is None
            if self.tools.policy.scanner._blocked_tool_input(raw, probe):
                raise ValueError
            arguments = _tool_scalar_object(raw) if raw.isascii() else None
            if arguments is None:
                arguments = _load_json(raw)
            if not isinstance(arguments, dict):
                raise ValueError
            self.tools.check([name, arguments])
        except Exception:
            raise PermissionError("Tool request denied") from None

        try:
            result = await call_openai_tool(session, {
                "type": "function", "function": {"name": name, "arguments": arguments},
            })
            if not isinstance(result, CallToolResult) or result.is_error or result.result_type != "complete":
                raise ValueError
            fields = result.model_dump(mode="json", by_alias=True, exclude_none=True)
            return CallToolResult.model_validate(self.tools.mask_result(fields))
        except Exception:
            raise PermissionError("Tool dispatch or result denied") from None
