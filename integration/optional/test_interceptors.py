"""Check the experimental host interface without installing CPEX."""
import io
import json
import unittest

from streamredact_adapter.agent import _audit_context
from streamredact_adapter.interceptors import Interceptors


class InterceptorTests(unittest.TestCase):
    def setUp(self):
        self.service = Interceptors(["DEMO-[0-9]{6}"])

    def invoke(self, phase, payload, **kwargs):
        params = {"phase": phase, "event": "tools/call", "payload": payload,
                  "name": "streamredact-check" if phase == "request" else "streamredact-mask"}
        return self.service.handle("interceptor/invoke", {**params, **kwargs})

    def test_discover_and_fail_closed(self):
        hooks = self.service.handle("interceptors/list")["interceptors"]
        self.assertEqual([h["type"] for h in hooks], ["validation", "mutation"])
        self.assertTrue(all(h["mode"] == "active" and not h["failOpen"] for h in hooks))
        self.assertFalse(self.service.handle("interceptors/list", {"event": "ping"})["interceptors"])
        for override in [{"config": {"patterns": []}}, {"name": "streamredact-mask"}, {"event": "ping"}]:
            with self.assertRaises(ValueError):
                self.invoke("request", {}, **override)

    def test_dispatch(self):
        target = io.BytesIO()
        for args in ({"q": "DEMO-123456"}, {"DEMO-123456": 0}, {"q": [r'{"k":"DEMO-12345\u0036"}']},
                     {"q": float("nan")}, [], None):
            payload = {"method": "tools/call", "params": {"name": "logs", "arguments": args}}
            decision = self.invoke("request", payload)
            if decision["valid"]:
                target.write(json.dumps(payload).encode())
            self.assertEqual(decision["severity"], "error")
            self.assertNotIn("DEMO", str(decision))
        self.assertEqual(target.tell(), 0)
        clean = {"method": "tools/call", "params": {"name": "logs", "arguments": {"q": "한글"}}}
        if self.invoke("request", clean)["valid"]:
            target.write(json.dumps(clean).encode())
        self.assertEqual(json.loads(target.getvalue()), clean)
        clean["params"]["_meta"] = {"key": "DEMO-123456"}
        self.assertFalse(self.invoke("request", clean)["valid"])

    def test_join_text_blocks(self):
        def result(*parts):
            return {"content": [{"type": "text", "text": text} for text in parts]}

        split = result("DEMO-", "", "123456")
        self.assertFalse(self.invoke("response", split)["modified"])
        with self.assertRaises(ValueError):
            Interceptors(["DEMO"], join_text_blocks="false")
        self.service = Interceptors(["DEMO-[0-9]{6}"], join_text_blocks=True)
        for body in (split, result('{"note":"DEMO-', r'12345\u0036"}')):
            with self.assertRaisesRegex(PermissionError, "^Tool result denied$"):
                self.invoke("response", body)
        safe = result("DEMO-123456", " and ", "DEMO-12345x")
        self.assertEqual(self.invoke("response", safe)["payload"],
                         result("[REDACTED]", " and ", "DEMO-12345x"))
        self.assertEqual(safe["content"][0]["text"], "DEMO-123456")

    def test_joined_view_uses_exact_host_separator_after_masking(self):
        for value in (None, 1, [], "\ud800"):
            with self.assertRaises(ValueError):
                Interceptors(["demo"], join_text_blocks=True, text_block_separator=value)
        with self.assertRaises(ValueError):
            Interceptors(["demo"], text_block_separator=" ")
        body = {"content": [{"type": "text", "text": s} for s in ("id DEMO-123456", "", "end")]}
        for separator in (" ", "\n", "\r\n", "✨"):
            self.service = Interceptors(
                [r"DEMO-[0-9]{6}", r"\[REDACTED\]  end"], join_text_blocks=True,
                text_block_separator=separator,
            )
            if separator == " ":
                with self.assertRaises(PermissionError):
                    self.invoke("response", body)
            else:
                result = self.invoke("response", body)["payload"]
                self.assertEqual([b["text"] for b in result["content"]], ["id [REDACTED]", "", "end"])

    def test_complete_field_matches_streaming_scanner_and_marker(self):
        scanner = Interceptors([r"\bDEMO-[0-9]{6}\b", "abcd", "cdef", "ab"]).tools.policy.scanner
        for width in (0, 244, 245, 246, 255, 256, 257, 16378, 32760, 1048576):
            for suffix in (b"", b" DEMO-123456", b" DEMO-123456x", b"abcdefab", b"DEMO-123456"):
                raw = b"x" * width + suffix
                parts = [raw[:-3], raw[-3:]]
                hit = scanner.scan_chunks(parts)
                self.assertEqual(scanner.scan_chunks([raw]), hit)
                stream = scanner.redactor(replacement=b"[REDACTED]")
                expected = b"".join(stream.push(chunk) for chunk in parts) + stream.finish()
                self.assertEqual(scanner._mask_tool(raw.decode()), expected.decode() if hit else None)

    def test_mask_decodes_strictly_before_release(self):
        text = "DEMO-123456\x00🙂한"
        scanner = self.service.tools.policy.scanner
        self.assertEqual(scanner._mask_tool(text), "[REDACTED]\x00🙂한")
        self.service = Interceptors([r"\xF0"])
        with self.assertRaises(UnicodeDecodeError):
            self.service.tools.policy.scanner._mask_tool(text)
        with self.assertRaisesRegex(PermissionError, "^Tool result denied$"):
            self.invoke("response", {"content": [{"type": "text", "text": text}]})

    def test_atomic_result(self):
        raw = {"content": [{"type": "text", "text": "한글 DEMO-123456"}],
               "structuredContent": {"rows": ["DEMO-123456"]}, "_meta": {"copy": "DEMO-123456"}}
        out = self.invoke("response", raw)
        self.assertTrue(out["modified"])
        self.assertEqual(str(out).count("[REDACTED]"), 3)
        self.assertNotIn("DEMO-", str(out))
        self.assertEqual(str(raw).count("DEMO-"), 3)
        self.assertFalse(self.invoke("response", out["payload"])["modified"])

    def test_leading_marker_checks_residue_and_preserves_json_validation(self):
        raw = {"content": [{"type": "text", "text": "DEMO-123456 한글"}]}
        clean = self.invoke("response", raw)["payload"]
        self.assertEqual(clean["content"][0]["text"], "[REDACTED] 한글")
        embedded = {"content": [], "row": r'["DEMO-123456","DEMO-12345\u0036"]'}
        with self.assertRaises(PermissionError):
            self.invoke("response", embedded)
        self.service = Interceptors(["DEMO-[0-9]{6}", "REDACTED"])
        audit = {}
        token = _audit_context.set(audit)
        try:
            with self.assertRaises(PermissionError):
                self.invoke("response", raw)
            self.assertEqual(audit, {"rule_id": "rule/1"})
        finally:
            _audit_context.reset(token)

    def test_embedded_audit_order(self):
        policy = Interceptors(["SECOND", "FIRST", "RAW"]).tools.policy
        for text, rule in [
            (r'{"rows":["FIR\u0053T","SECON\u0044"]}', 1),
            (r'{"a":"FIR\u0053T","b":"RAW"}', 2),
            (r'{"x":"RAW","x":"duplicate"}', 2),
            (r'{"rows":[{"SECON\u0044":"ok"}]}', 0),
            (r'{"a":0.5,"b":"FIR\u0053T"}', 1),
        ]:
            audit = {}
            token = _audit_context.set(audit)
            try:
                self.assertTrue(policy.inspect_tool_result(text))
                self.assertEqual(audit, {"rule_id": f"rule/{rule}"})
            finally:
                _audit_context.reset(token)

    def test_unsupported_and_residual(self):
        for bad in ({"content": [{"type": "image"}]}, {"content": [], "DEMO-123456": 1},
                    {"content": [], "x": r'{"k":"DEMO-12345\u0036"}'}, {"content": [], "x": object()}):
            with self.assertRaisesRegex(PermissionError, "^Tool result denied$"):
                self.invoke("response", bad)


if __name__ == "__main__":
    unittest.main()
