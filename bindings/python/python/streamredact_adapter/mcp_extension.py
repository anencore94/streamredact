"""Experimental SEP-2624 methods for a trusted Python MCP SDK 2.4 host."""
from mcp import MCPError, Method
from mcp.server.extension import Extension
from pydantic import BaseModel, ConfigDict

from .interceptors import Interceptors


class Envelope(BaseModel):
    """Keep arbitrary nested event and result fields for the policy handler."""

    model_config = ConfigDict(extra="allow")


LIST = Method("interceptors/list", Envelope, Envelope)
INVOKE = Method("interceptor/invoke", Envelope, Envelope)


class InterceptorExtension(Extension):
    identifier = "io.modelcontextprotocol/interceptors"

    def __init__(self, patterns, *, join_text_blocks=False, text_block_separator=""):
        self._hooks = Interceptors(
            patterns, join_text_blocks=join_text_blocks, text_block_separator=text_block_separator,
        )

    def settings(self):
        return {"supportedEvents": ["tools/call"]}

    def _dispatch(self, method, params):
        return self._hooks.handle(method, params)

    def methods(self):
        def bind(method):
            async def handle(ctx, params):
                try:
                    return Envelope(**self._dispatch(method.name, params.model_dump()))
                except Exception:
                    raise MCPError(-32000, "Interceptor failed") from None

            return method.server_binding(handle)

        return [bind(LIST), bind(INVOKE)]

class GoInterceptorExtension(InterceptorExtension):
    """Wire format of the working group's experimental Go SDK at b488d14."""

    def _dispatch(self, method, params):
        if method != INVOKE.name:
            return super()._dispatch(method, params)
        if params.get("phase") == "request":
            # The Go middleware sends CallToolParams without a method wrapper.
            payload = params.get("payload")
            if not isinstance(payload, dict) or "method" in payload or "params" in payload:
                raise ValueError("expected tool parameters")
            params = {**params, "payload": {"method": "tools/call", "params": payload}}
        result = super()._dispatch(method, params)
        common = {k: result[k] for k in ("interceptor", "type", "phase")}
        if result["type"] == "validation":
            verdict = {k: v for k, v in result.items() if k not in common}
            return {**common, "validation": verdict}
        # Both payload locations must contain only the sanitized result.
        return {**common, "mutation": {"modified": result["modified"], "payload": result["payload"]},
                "payload": result["payload"]}
