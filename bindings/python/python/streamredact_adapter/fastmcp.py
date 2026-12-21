"""Optional server middleware for foreground tools in standalone FastMCP 3."""

from fastmcp.server.middleware import Middleware
from fastmcp.tools.base import ToolResult
from mcp.types import TextContent

from .interceptors import ToolPolicy


class StreamRedactMiddleware(Middleware):
    """Check decoded tool arguments before dispatch and mask text results."""

    def __init__(self, patterns, *, join_text_blocks=False, text_block_separator=""):
        self.tools = ToolPolicy(
            patterns, join_text_blocks=join_text_blocks, text_block_separator=text_block_separator,
        )

    async def on_call_tool(self, context, call_next):
        try:
            request = context.message
            # FastMCP reconstructs the middleware message and keeps task
            # metadata on the original MCP request context.
            rpc = context.fastmcp_context.request_context
            if rpc is None or rpc.experimental.is_task:
                raise ValueError("expected a foreground MCP request")
            meta = rpc.meta.model_dump(mode="json", by_alias=True) if rpc.meta is not None else None
            self.tools.check([request.name, request.arguments, meta])
            result = await call_next(context)
            if not isinstance(result, ToolResult) or result.is_error:
                raise ValueError("unsupported result")
            # Rebuild from checked values only. A handler can retain its
            # original object and clients may read more than the text copy.
            cleaned = self.tools.mask_result(result.model_dump(mode="json", by_alias=True, exclude_none=True))
            return ToolResult(
                content=[TextContent.model_validate(item) for item in cleaned["content"]],
                structured_content=cleaned.get("structured_content"),
                meta=cleaned.get("meta"),
            )
        except Exception:
            # Do not expose a handler exception, validation input or partial
            # output. Cancellation propagates, and dispatch is never retried.
            return ToolResult(content="Tool request or result denied", is_error=True)
