"""Exercise the public CPEX hook contract against installed bindings."""
import unittest
from pathlib import Path

from cpex.framework import (
    GlobalContext, PluginConfig, PluginContext, PluginManager, ToolPostInvokePayload, ToolPreInvokePayload,
)
from streamredact_adapter.contextforge import StreamRedactPlugin


CONFIG = Path(__file__).resolve().parents[2] / "examples/mcp/contextforge.yaml"


class Hooks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context = PluginContext(global_context=GlobalContext(request_id="demo"))
        self.plugin = StreamRedactPlugin(PluginConfig(
            name="guard", kind="streamredact_adapter.contextforge.StreamRedactPlugin",
            hooks=["tool_pre_invoke", "tool_post_invoke"],
            config={"dlp_patterns": ["DEMO-[0-9]{6}"]}))

    async def test_manager(self):
        manager = PluginManager(str(CONFIG))
        await manager.initialize()
        self.addAsyncCleanup(manager.shutdown)
        context = GlobalContext(request_id="managed")
        pre, _ = await manager.invoke_hook("tool_pre_invoke", ToolPreInvokePayload(
            name="logs", args={"q": "DEMO-123456"}), context)
        self.assertFalse(pre.continue_processing)
        post, _ = await manager.invoke_hook("tool_post_invoke", ToolPostInvokePayload(
            name="logs", result={"content": [{"type": "text", "text": "DEMO-123456"}]}), context)
        self.assertEqual(post.modified_payload.result["content"][0]["text"], "[REDACTED]")

    async def test_dispatch(self):
        for args, allowed in [({}, True), ({"DEMO-123456": 1}, False),
                              ({"x": [r'{"k":"DEMO-12345\u0036"}']}, False)]:
            result = await self.plugin.tool_pre_invoke(
                ToolPreInvokePayload(name="search", args=args), self.context)
            self.assertEqual(result.continue_processing, allowed)
            self.assertNotIn("DEMO-", str(result))

    async def test_copies(self):
        original = {"content": [{"type": "text", "text": "한글 DEMO-123456"}],
                    "structuredContent": {"rows": ["DEMO-123456"]}, "_meta": {"x": "DEMO-123456"}}
        result = await self.plugin.tool_post_invoke(
            ToolPostInvokePayload(name="search", result=original), self.context)
        self.assertTrue(result.continue_processing)
        self.assertEqual(str(result.modified_payload.result).count("[REDACTED]"), 3)
        self.assertEqual(str(original).count("DEMO-"), 3)

    async def test_joined_blocks_stop_release(self):
        plugin = StreamRedactPlugin(PluginConfig(
            name="joined", kind="streamredact_adapter.contextforge.StreamRedactPlugin",
            hooks=["tool_post_invoke"],
            config={"dlp_patterns": ["DEMO-[0-9]{6}"], "dlp_join_text_blocks": True}))
        result = {"content": [{"type": "text", "text": t} for t in ("DEMO-12", "3456")]}
        post = await plugin.tool_post_invoke(ToolPostInvokePayload(name="logs", result=result), self.context)
        self.assertFalse(post.continue_processing)
        self.assertIsNone(post.modified_payload)
        self.assertNotIn("DEMO-", str(post))

    async def test_closed(self):
        for result in [{}, {"content": [{"type": "image"}]}, {"content": [], "DEMO-123456": 1}]:
            out = await self.plugin.tool_post_invoke(
                ToolPostInvokePayload(name="search", result=result), self.context)
            self.assertFalse(out.continue_processing)
            self.assertIsNone(out.modified_payload)


if __name__ == "__main__":
    unittest.main()
