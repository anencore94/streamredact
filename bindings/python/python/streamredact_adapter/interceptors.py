"""Experimental SEP-2624 handlers for a trusted host with decoded MCP events.

The host authenticates callers, enforces message limits and rejects duplicate
JSON keys before decoding. Never dispatch or return raw input on an exception.
"""
from streamredact_native import Scanner

from .agent import AgentPolicy, _json_fields, _record_hit

_HOOKS = (
    ("streamredact-check", "validation", "request"),
    ("streamredact-mask", "mutation", "response"),
)


class ToolPolicy:
    """Shared policy for decoded tool arguments and text-only MCP results."""

    def __init__(self, patterns, *, join_text_blocks=False, text_block_separator=""):
        if not isinstance(patterns, list) or not patterns or not all(
                isinstance(p, str) and p for p in patterns):
            raise ValueError("configure nonempty dlp_patterns")
        if not isinstance(join_text_blocks, bool):
            raise ValueError("join_text_blocks must be boolean")
        if not isinstance(text_block_separator, str) or (text_block_separator and not join_text_blocks):
            raise ValueError("text_block_separator requires a string and joined text checks")
        text_block_separator.encode("utf-8")  # Reject lone surrogates at configuration time.
        self.join_text_blocks = join_text_blocks
        self.text_block_separator = text_block_separator
        self.policy = AgentPolicy(Scanner(patterns, []))

    def check(self, value):
        for field in _json_fields(value):
            if self.policy.inspect_tool_result(field):
                raise ValueError("restricted field")

    def _mask(self, value, depth=0):
        if depth > 32:
            raise ValueError("nesting limit")
        if isinstance(value, str):
            # A negative scan already verifies plain strings. JSON-shaped text
            # still needs the embedded-document check even without a raw hit.
            output = self.policy.scanner._mask_tool(value)
            if output is None:
                if value.lstrip().startswith(("{", "[", '"')):
                    self.check(value)
                return value
            # A leading marker is never a JSON array. Recheck the exact bytes
            # for residual matches without raising a JSON syntax exception.
            if output.startswith(b"[REDACTED]"):
                if (hit := self.policy.scanner.scan_chunks([output])) is not None:
                    _record_hit("rule", hit)
                    raise ValueError("restricted field")
                return output.decode()
            masked = output.decode()
            self.check(masked)
            return masked
        if isinstance(value, list):
            return [self._mask(v, depth + 1) for v in value]
        if isinstance(value, dict):
            result = {}
            for key, child in value.items():
                if not isinstance(key, str):
                    raise ValueError("expected string key")
                self.check(key)
                result[key] = self._mask(child, depth + 1)
            return result
        self.check(value)
        return value

    def mask_result(self, result):
        if not isinstance(result, dict) or not isinstance(result.get("content"), list) or any(
                not isinstance(item, dict) or item.get("type") != "text"
                or not isinstance(item.get("text"), str) for item in result["content"]):
            raise ValueError("expected text-only tool result")
        cleaned = self._mask(result)
        # Some hosts concatenate text blocks verbatim. Check the exact released
        # view after masking, without changing block boundaries or annotations.
        if self.join_text_blocks and len(cleaned["content"]) > 1:
            self.check(self.text_block_separator.join(item["text"] for item in cleaned["content"]))
        return cleaned


class Interceptors:
    """Return method results. The host owns JSON-RPC errors, IDs and transport."""

    def __init__(self, patterns, *, join_text_blocks=False, text_block_separator=""):
        self.tools = ToolPolicy(
            patterns, join_text_blocks=join_text_blocks, text_block_separator=text_block_separator,
        )

    def handle(self, method, params=None):
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise ValueError("expected interceptor parameters")
        if method == "interceptors/list":
            return {"interceptors": [
                {"name": name, "type": kind, "mode": "active", "failOpen": False,
                 "hooks": [{"events": ["tools/call"], "phase": phase}]}
                for name, kind, phase in _HOOKS if params.get("event", "tools/call") == "tools/call"
            ]}
        if method != "interceptor/invoke" or params.get("event") != "tools/call":
            raise ValueError("unsupported interceptor event")
        if params.get("config") not in (None, {}):
            raise ValueError("per-call policy overrides are unsupported")
        for name, kind, phase in _HOOKS:
            if (params.get("name"), params.get("phase")) == (name, phase):
                break
        else:
            raise ValueError("unsupported interceptor or phase")
        out = {"interceptor": name, "type": kind, "phase": phase}
        payload = params.get("payload")
        if phase == "request":
            try:
                if not isinstance(payload, dict) or payload.get("method") != "tools/call":
                    raise ValueError
                args = payload.get("params")
                if (not isinstance(args, dict) or not isinstance(args.get("name"), str)
                        or not args["name"].strip() or not isinstance(args.get("arguments", {}), dict)):
                    raise ValueError
                self.tools.check(payload)
            except Exception:
                return dict(out, valid=False, severity="error",
                            messages=[{"message": "Tool policy denied", "severity": "error"}])
            return dict(out, valid=True)
        try:
            clean = self.tools.mask_result(payload)
            return dict(out, modified=clean != payload, payload=clean)
        except Exception:
            raise PermissionError("Tool result denied") from None

    async def middleware(self, message, call_next):
        """Install last on an MCP Python SDK 2.4 Client, with caching disabled."""
        if message.method != "tools/call":
            return await call_next(message)
        verdict = self.handle("interceptor/invoke", {
            "name": "streamredact-check", "event": message.method, "phase": "request",
            "payload": {"method": message.method, "params": dict(message.params)},
        })
        if verdict["valid"] is not True:
            raise PermissionError("Tool policy denied")
        try:
            result = await call_next(message)
        except Exception:
            raise PermissionError("Tool dispatch failed") from None
        return self.handle("interceptor/invoke", {
            "name": "streamredact-mask", "event": message.method, "phase": "response",
            "payload": result,
        })["payload"]

    async def server_middleware(self, ctx, call_next):
        """Guard Python SDK 2.4 tools/call before handler validation and on return."""
        if ctx.method != "tools/call":
            return await call_next(ctx)

        from mcp import MCPError
        from mcp.types import CallToolResult

        async def dispatch(message):
            result = await call_next(message)
            if isinstance(result, dict):
                result = CallToolResult.model_validate(result)
            # Tool failures can include exception strings or raw input.
            if (not isinstance(result, CallToolResult) or result.is_error
                    or result.result_type != "complete"):
                raise ValueError("unsupported tool result")
            return result.model_dump(mode="json", by_alias=True, exclude_none=True)

        try:
            if ctx.params is None or ctx.request_id is None:
                raise ValueError("expected a tool request")
            return await self.middleware(ctx, dispatch)
        except Exception:
            raise MCPError(-32000, "Tool request or result denied") from None
