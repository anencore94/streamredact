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

    async def test_embedded_documents_before_and_after_dispatch(self):
        prefix = '{"count":2,"rows":[{"note":"' + "x" * (1 << 20) + '"},{"note":"'
        for text, allowed in [
            (prefix + r'DEMO-12345\u0058"}]}', True),
            (prefix + r'DEMO-12345\u0036"}]}', False),
            (r'[{"D\u0045MO-123456":"ok"}]', False),
            (r'{"x":"ok","\u0078":"ok"}', False),
            ('[compiler] warning', True),
        ]:
            with self.subTest(size=len(text), allowed=allowed):
                pre = await self.plugin.tool_pre_invoke(
                    ToolPreInvokePayload(name="logs", args={"q": text}), self.context)
                self.assertEqual(pre.continue_processing, allowed)
                original = {"content": [{"type": "text", "text": text}]}
                post = await self.plugin.tool_post_invoke(
                    ToolPostInvokePayload(name="logs", result=original), self.context)
                self.assertEqual(post.continue_processing, allowed)
                if allowed:
                    self.assertEqual(post.modified_payload.result, original)
                else:
                    self.assertIsNone(post.modified_payload)
                    self.assertEqual(post.violation.code, "TOOL_DENIED")
                    self.assertNotIn("DEMO-", str(post))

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

    async def test_space_separated_blocks(self):
        plugin = StreamRedactPlugin(PluginConfig(
            name="spaced", kind="streamredact_adapter.contextforge.StreamRedactPlugin",
            hooks=["tool_post_invoke"], config={"dlp_patterns": [r"DEMO [0-9]{6}"],
                                               "dlp_join_text_blocks": True, "dlp_text_block_separator": " "}))
        for tail, allowed in (("123456", False), ("12345X", True)):
            result = {"content": [{"type": "text", "text": t} for t in ("DEMO", tail)]}
            post = await plugin.tool_post_invoke(ToolPostInvokePayload(name="logs", result=result), self.context)
            self.assertEqual(post.continue_processing, allowed)
            if allowed:
                self.assertEqual(post.modified_payload.result, result)
            else:
                self.assertIsNone(post.modified_payload)

    async def test_closed(self):
        for result in [{}, {"content": [{"type": "image"}]}, {"content": [], "DEMO-123456": 1}]:
            out = await self.plugin.tool_post_invoke(
                ToolPostInvokePayload(name="search", result=result), self.context)
            self.assertFalse(out.continue_processing)
            self.assertIsNone(out.modified_payload)


if __name__ == "__main__":
    unittest.main()
