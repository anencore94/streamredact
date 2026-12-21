"""Optional ContextForge tool hooks. The host owns enforcement and dispatch."""

from cpex.framework import Plugin, PluginViolation, ToolPostInvokeResult, ToolPreInvokeResult

from .interceptors import ToolPolicy


def _deny(result):
    return result(continue_processing=False, violation=PluginViolation(
        reason="StreamRedact", description="Tool policy denied", code="TOOL_DENIED"))


class StreamRedactPlugin(Plugin):
    """Block decoded arguments and mask strings in text-only tool results."""

    def __init__(self, config):
        super().__init__(config)
        settings = config.config or {}
        self.tools = ToolPolicy(
            settings.get("dlp_patterns"),
            join_text_blocks=settings.get("dlp_join_text_blocks", False),
            text_block_separator=settings.get("dlp_text_block_separator", ""),
        )

    async def tool_pre_invoke(self, payload, context, extensions=None):
        try:
            self.tools.check([payload.name, payload.args])
        except Exception:
            return _deny(ToolPreInvokeResult)
        return ToolPreInvokeResult()

    async def tool_post_invoke(self, payload, context, extensions=None):
        try:
            cleaned = self.tools.mask_result(payload.result)
            return ToolPostInvokeResult(modified_payload=payload.model_copy(update={"result": cleaned}))
        except Exception:
            return _deny(ToolPostInvokeResult)
