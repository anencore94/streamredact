"""Optional ContextForge tool hooks. The host owns enforcement and dispatch."""

from cpex.framework import Plugin, PluginViolation, ToolPostInvokeResult, ToolPreInvokeResult
from streamredact_native import Scanner

from .agent import AgentPolicy, _json_fields


def _deny(result):
    return result(continue_processing=False, violation=PluginViolation(
        reason="StreamRedact", description="Tool policy denied", code="TOOL_DENIED"))


class StreamRedactPlugin(Plugin):
    """Block decoded arguments and mask strings in text-only tool results."""

    def __init__(self, config):
        super().__init__(config)
        patterns = (config.config or {}).get("dlp_patterns")
        if not isinstance(patterns, list) or not patterns or not all(
                isinstance(p, str) and p for p in patterns):
            raise ValueError("configure nonempty dlp_patterns")
        self.policy = AgentPolicy(Scanner(patterns, []))
        self._redactor()  # reject unsupported patterns at startup

    def _redactor(self):
        return self.policy.scanner.redactor(replacement=b"[REDACTED]")

    def _check(self, value):
        for field in _json_fields(value):
            if self.policy.inspect_tool_result(field):
                raise ValueError("restricted field")

    def _mask(self, value, depth=0):
        if depth > 64:
            raise ValueError("nesting limit")
        if isinstance(value, str):
            stream = self._redactor()
            return (stream.push(value.encode()) + stream.finish()).decode()
        if isinstance(value, list):
            return [self._mask(v, depth + 1) for v in value]
        if isinstance(value, dict):
            return {k: self._mask(v, depth + 1) for k, v in value.items()}
        return value

    async def tool_pre_invoke(self, payload, context, extensions=None):
        try:
            self._check([payload.name, payload.args])
        except Exception:
            return _deny(ToolPreInvokeResult)
        return ToolPreInvokeResult()

    async def tool_post_invoke(self, payload, context, extensions=None):
        try:
            content = payload.result["content"]
            if not isinstance(content, list) or any(
                    item["type"] != "text" or not isinstance(item["text"], str)
                    for item in content):
                return _deny(ToolPostInvokeResult)
            cleaned = self._mask(payload.result)
            self._check(cleaned)
            return ToolPostInvokeResult(modified_payload=payload.model_copy(update={"result": cleaned}))
        except Exception:
            return _deny(ToolPostInvokeResult)
