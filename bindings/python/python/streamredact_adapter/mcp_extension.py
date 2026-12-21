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

    def __init__(self, patterns, *, join_text_blocks=False):
        self._hooks = Interceptors(patterns, join_text_blocks=join_text_blocks)

    def settings(self):
        return {"supportedEvents": ["tools/call"]}

    def methods(self):
        def bind(method):
            async def handle(ctx, params):
                try:
                    return Envelope(**self._hooks.handle(method.name, params.model_dump()))
                except Exception:
                    raise MCPError(-32000, "Interceptor failed") from None

            return method.server_binding(handle)

        return [bind(LIST), bind(INVOKE)]
