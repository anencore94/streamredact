"""Explicit LiteLLM MCP client helpers for a trusted, already opened SDK session."""

from streamredact_native.streamredact_native import _tool_scalar_object

from .agent import AgentPolicy, Scanner, _audit_context, _load_json
from .interceptors import ToolPolicy


def _inspect_object(tools, raw):
    # The native check handles plain text only. Keep custom checks,
    # transforms and first-hit audit ordering on the original path.
    policy = tools.policy
    if (type(tools) is ToolPolicy and type(policy) is AgentPolicy and type(policy.scanner) is Scanner
            and "check" not in vars(tools) and "inspect_tool_result" not in vars(policy)
            and not policy.normalize and policy.code_index is None and policy.rename_index is None
            and _audit_context.get() is None):
        return policy.scanner._inspect_tool_object(raw)
    return None


def _field(item, key):
    # SDK responses can contain large unrelated items. Read only the fields
    # required for routing instead of materializing the entire turn.
    return item.get(key) if isinstance(item, dict) else getattr(item, key, None)


def _select(items, call_id, expected_name, *, id_field, call_type):
    if (not isinstance(items, list) or type(call_id) is not str or not call_id.strip()
            or type(expected_name) is not str or not expected_name.strip()):
        raise ValueError
    selected = None
    seen = set()
    for item in items:
        kind = _field(item, "type")
        key = _field(item, id_field)
        if type(kind) is not str or not kind:
            raise ValueError
        if key is None and kind != call_type:
            continue
        if type(key) is not str or not key.strip() or key in seen:
            raise ValueError
        seen.add(key)
        if key == call_id:
            caller = _field(item, "caller")
            if (kind != call_type or _field(item, "name") != expected_name
                    or (caller is not None and _field(caller, "type") != "direct")):
                raise ValueError
            selected = item
    if selected is None:
        raise ValueError
    return selected


def _response_call(response, call_id, expected_name):
    if (_field(response, "object") != "response" or _field(response, "status") != "completed"
            or _field(response, "error") is not None or _field(response, "incomplete_details") is not None):
        raise ValueError
    item = _select(_field(response, "output"), call_id, expected_name,
                   id_field="call_id", call_type="function_call")
    # LiteLLM's MCP helper only routes by name. Never discard a namespace.
    flags = (_field(item, "async"), _field(item, "async_"))
    if (_field(item, "status") != "completed" or _field(item, "namespace") is not None
            or any(flag is not None and flag is not False for flag in flags)):
        raise ValueError
    return {"name": expected_name, "arguments": _field(item, "arguments")}


def _snapshot(value, seen, depth=0):
    # Messages SDK inputs are already decoded. Own every container before
    # inspection so another task cannot change the arguments during dispatch.
    if depth > 32:
        raise ValueError
    if value is None or type(value) in (str, bool, int, float):
        return value
    # A decoded JSON tree has no aliases. Do not expand a shared graph.
    if id(value) in seen:
        raise ValueError
    seen.add(id(value))
    if type(value) is dict:
        out = {}
        for key, child in value.items():
            if type(key) is not str:
                raise ValueError
            out[key] = _snapshot(child, seen, depth + 1)
        return out
    if type(value) is list:
        return [_snapshot(child, seen, depth + 1) for child in value]
    raise ValueError


def _message_input(message, tool_use_id, expected_name):
    if (_field(message, "type") != "message" or _field(message, "role") != "assistant"
            or _field(message, "stop_reason") != "tool_use"):
        raise ValueError
    block = _select(_field(message, "content"), tool_use_id, expected_name,
                    id_field="id", call_type="tool_use")
    args = _field(block, "input")
    if _field(block, "toolset_name") is not None or type(args) is not dict:
        raise ValueError
    return _snapshot(args, set())


class LiteLLMTools:
    """Check Chat, Responses and Messages tool calls, then mask MCP results."""

    def __init__(self, patterns, *, text_block_separator=" "):
        self.tools = ToolPolicy(patterns, join_text_blocks=True, text_block_separator=text_block_separator)

    async def load_mcp_tools(self, session):
        """Check the catalog LiteLLM exposes to the model, without changing schemas."""
        return await self._catalog(session)

    async def load_response_tools(self, session):
        """Return the checked catalog in the OpenAI Responses tool format."""
        from litellm.mcp_client.tools import transform_mcp_tool_to_openai_responses_api_tool

        return await self._catalog(session, transform_mcp_tool_to_openai_responses_api_tool)

    async def load_message_tools(self, session):
        """Return the checked catalog in Anthropic Messages tool format."""
        from litellm.mcp_client.tools import transform_mcp_tool_to_anthropic_tool

        return await self._catalog(session, transform_mcp_tool_to_anthropic_tool)

    async def _catalog(self, session, convert=None):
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
            if convert is None:
                catalog = await load_mcp_tools(source, format="openai")
                names = [item["function"]["name"] for item in catalog]
            else:
                catalog = [convert(tool) for tool in await load_mcp_tools(source, format="mcp")]
                names = [item["name"] for item in catalog]
            # LiteLLM may return a partial catalog after a repeated cursor,
            # listing deadline or page cap. Never publish an ambiguous list.
            if (not source.complete or any(type(n) is not str or not n.strip() for n in names)
                    or len(set(names)) != len(names)):
                raise ValueError
            self.tools.check(catalog)
            return catalog
        except Exception:
            raise PermissionError("Tool catalog denied") from None

    async def call_response_tool(self, session, response, *, call_id, expected_name):
        """Dispatch one caller-authorized function from a completed Responses turn."""
        try:
            selected = _response_call(response, call_id, expected_name)
            self.tools.check(call_id)
        except Exception:
            raise PermissionError("Tool request denied") from None
        return await self.call_openai_tool(session, {"type": "function", "function": selected})

    async def call_message_tool(self, session, message, *, tool_use_id, expected_name):
        """Dispatch one direct tool_use block from a final Anthropic Message."""
        try:
            arguments = _message_input(message, tool_use_id, expected_name)
            self.tools.check([tool_use_id, expected_name, arguments])
        except Exception:
            raise PermissionError("Tool request denied") from None
        return await self._dispatch(session, expected_name, arguments)

    async def call_openai_tool(self, session, tool_call):
        """Dispatch a complete function call at most once. Never retry a denied result."""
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
            arguments = pending = None
            if raw.isascii():
                if len(raw) < 8192:
                    arguments = _tool_scalar_object(raw)
                else:
                    inspected = _inspect_object(self.tools, raw)
                    if inspected is not None:
                        arguments, pending = inspected
            if arguments is None:
                arguments = _load_json(raw)
            if not isinstance(arguments, dict):
                raise ValueError
            self.tools.check([name, arguments if pending is None else pending])
        except Exception:
            raise PermissionError("Tool request denied") from None

        return await self._dispatch(session, name, arguments)

    async def _dispatch(self, session, name, arguments):
        from litellm.mcp_client import call_openai_tool
        from mcp.types import CallToolResult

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
