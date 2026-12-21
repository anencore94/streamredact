"""Exercise complete request masking independently of the CLI reporting cap."""
from pathlib import Path
import random
import sys
import tempfile
import unittest

from streamredact_adapter.findings import MAX_FINDINGS, NamedRules

PATTERN = r"DEMO-[0-9]{6}\b"
VALUE = "DEMO-123456"
MARKER = "[REDACTED:pattern/0]"


class DenseMasking(unittest.TestCase):
    def test_borrowed_gateway_text_matches_the_byte_api(self):
        rules = NamedRules({"dlp_patterns": [PATTERN, "REF-[0-9]{4}", "한글"]})
        for text in ("", "clean", "🙂 " + VALUE, "x" * (1 << 20) + VALUE, "한글 REF-1234",
                     "a\ud800 " + VALUE, "\udfff", "REF-1234 " * 4096, "a\x00" + VALUE):
            data = text.encode("utf-8", errors="surrogatepass")
            self.assertEqual(rules.first_text(text), rules.first(data))
            self.assertEqual(rules.mask_for_gateway(text), (rules.mask(text)[0], None))
        with self.assertRaises(ValueError):
            rules.scanner._mask_gateway(VALUE, [])

    def test_gateway_returns_text_directly_and_keeps_replacement_decoding(self):
        rules = NamedRules({"dlp_patterns": [PATTERN]})
        self.assertIsNone(rules.scanner._mask_gateway("clean", [b"marker"]))
        for marker in (b"", b"\x00", "비공개".encode(), b"\xff"):
            output = rules.scanner._mask_gateway(VALUE + "!", [marker])
            self.assertIsInstance(output, str)
            self.assertEqual(output, marker.decode("utf-8", errors="replace") + "!")
        split = NamedRules({"dlp_patterns": [r"\xF0"]})
        self.assertEqual(split.mask_for_gateway("🙂")[0], split.mask("🙂")[0])

    def test_named_masks_match_restart_semantics(self):
        rng = random.Random(20261221)
        settings = {"dlp_patterns": ["ab", "abc", r"\bc", r"4[0-9]{15}", PATTERN],
                    "dlp_luhn": [3], "dlp_proximity": [["account", "transfer", 4]]}
        rules = NamedRules(settings)
        atoms = ["abc", "abcabc", "메모🙂", " 4111111111111111 ", "4111111111111119",
                 "account -> transfer ", " ", VALUE, "x", "DEMO-1234567", "c"]
        for size in (0, 1, 255, 256, 16370, 16383, 16384, 65536):
            for _ in range(10):
                text = "x" * size + "".join(rng.choices(atoms, k=40))
                # The indexed template forces the existing streaming scan for
                # each suffix and produces the same markers as the default.
                self.assertEqual(rules.mask_for_gateway(text), (rules.mask(text)[0], None))
                self.assertEqual(rules.mask(text), rules.mask(text, "[REDACTED:{rule!s}]"))
        self.assertEqual(rules.mask("abc")[1], ["pattern/0", "pattern/2"])
        with self.assertRaises(ValueError):
            rules.scanner._mask_named(b"abc", [])

    def test_reports_stay_bounded_while_masking_covers_the_field(self):
        rules = NamedRules({"dlp_patterns": [PATTERN]})
        for count in (MAX_FINDINGS - 1, MAX_FINDINGS, MAX_FINDINGS + 1):
            raw = (VALUE + " ") * count + VALUE + "7"
            self.assertEqual(len(list(rules.findings(raw.encode()))), min(MAX_FINDINGS, count))
            masked, names = rules.mask(raw)
            self.assertEqual(masked, (MARKER + " ") * count + VALUE + "7")
            self.assertEqual(names, ["pattern/0"] * count)

    def test_code_before_pattern_keeps_report_order(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.py"
            reference = "abcdefghijklmnopqrstuvwxyz012345"
            source.write_text(reference)
            rules = NamedRules({"dlp_patterns": [PATTERN], "dlp_code_files": [str(source)],
                                "dlp_code_width": 32})
            masked, names = rules.mask(reference + " " + VALUE)
            self.assertEqual(masked, "[REDACTED:code/source.py] " + MARKER)
            self.assertEqual(names, ["pattern/0", "code/source.py"])

    def test_mixed_rules_and_multibyte_markers_across_large_field(self):
        rules = NamedRules({"dlp_patterns": [PATTERN, "REF-[0-9]{4}"]})
        prefix = "메시지🙂 " * 6000
        count = MAX_FINDINGS // 2 + 1
        raw = VALUE + " " + prefix + (VALUE + " REF-1234 ") * count + "DEMO-1234567"
        masked, names = rules.mask(raw, template="〈{rule}〉")
        expected = "〈pattern/0〉 " + prefix + "〈pattern/0〉 〈pattern/1〉 " * count
        self.assertEqual(masked, expected + "DEMO-1234567")
        self.assertEqual(names, ["pattern/0"] + ["pattern/0", "pattern/1"] * count)
        self.assertEqual(rules.mask("safe 🙂"), ("safe 🙂", []))

    def test_code_only_and_overlapping_code_keep_original_priority(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.py"
            reference = "abcdefghijklmnopqrstuvwxyz012345"
            source.write_text(reference)
            settings = {"dlp_code_files": [str(source)], "dlp_code_width": 32}
            rules = NamedRules(settings)
            self.assertEqual(rules.mask_for_gateway("clean"), ("clean", None))
            self.assertEqual(rules.mask("clean"), ("clean", []))
            self.assertEqual(rules.mask(reference), ("[REDACTED:code/source.py]", ["code/source.py"]))
            rules = NamedRules({**settings, "dlp_patterns": [reference]})
            self.assertEqual(rules.mask_for_gateway(reference), (None, "code/source.py"))
            self.assertEqual(rules.first_text(reference), rules.first(reference.encode()))
            self.assertEqual(rules.mask(reference), (MARKER, ["pattern/0", "code/source.py"]))


class LiveMasking(unittest.TestCase):
    def test_native_named_mask_before_dispatch(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from test_litellm_unified import ROUTES, call, proxy

        with proxy({"dlp_patterns": [PATTERN], "dlp_action": "mask"}) as (port, provider):
            path, body = ROUTES["chat"]
            count = 32768
            raw = (VALUE + " ") * count + VALUE + "7"
            before = provider.snapshot()
            status, reply = call(port, path, body(raw))
            self.assertEqual(status, 200, reply[:200])
            self.assertEqual(provider.snapshot()[2], before[2] + 1)
            sent = provider.bodies[-1][1]["messages"][-1]["content"]
            self.assertEqual(sent, (MARKER + " ") * count + VALUE + "7")

    def test_provider_receives_complete_masks_and_no_bytes_for_code(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from test_litellm_unified import ROUTES, call, proxy

        with tempfile.TemporaryDirectory() as folder:
            reference = "def calculate_usage(units): return units*137+1234567"
            source = Path(folder) / "source.py"
            source.write_text(reference)
            settings = {"dlp_patterns": [PATTERN], "dlp_action": "mask",
                        "dlp_code_files": [str(source)], "dlp_code_width": 32}
            with proxy(settings) as (port, provider):
                path, body = ROUTES["chat"]
                count = 32768
                raw = (VALUE + " ") * count
                status, _ = call(port, path, body(raw + "done"))
                self.assertEqual(status, 200)
                sent = provider.bodies[-1][1]["messages"][-1]["content"]
                self.assertEqual(sent, (MARKER + " ") * count + "done")
                before = provider.snapshot()
                status, _ = call(port, path, body(raw + reference))
                self.assertEqual(status, 400)
                self.assertEqual(provider.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
