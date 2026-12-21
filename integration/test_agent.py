"""A coding agent returns file contents to a model after a function call."""

import copy
import json
import random
import unittest

from streamredact_adapter._chat_policy import inspect_messages
from streamredact_adapter.agent import AgentPolicy, _call_fields, _json_fields, _load_json
from streamredact_native import CodeIndex, Scanner


def transcript():
    return {
        "model": "demo",
        "tools": [{"type": "function", "function": {
            "name": "read_file", "description": "Read a workspace file",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                           "required": ["path"], "additionalProperties": False},
            "strict": True,
        }}],
        "tool_choice": {"type": "function", "function": {"name": "read_file"}},
        "messages": [
            {"role": "developer", "content": "Review the project."},
            {"role": "user", "content": "Read the module."},
            {"role": "assistant", "content": None, "tool_calls": [{
                "type": "function", "id": "call_1",
                "function": {"name": "read_file", "arguments": '{"path":"src/main.rs"}'},
            }]},
            {"role": "tool", "tool_call_id": "call_1", "content": "fn main() {} // DEMO-123456x"},
        ],
    }


class AgentPolicyTests(unittest.TestCase):
    def setUp(self):
        self.scanner = Scanner([r"\bDEMO-[0-9]{6}\b"], [("account", "transfer", 4)])
        self.policy = AgentPolicy(self.scanner)
        self.data = transcript()
        self.call = self.data["messages"][2]["tool_calls"][0]
        self.result = self.data["messages"][-1]

    def test_tool_arguments_match_ordered_reference_fields(self):
        # Keep the pre-optimization adapter's validation and field order as the oracle.
        def reference(text):
            result = _load_json(text)
            if not isinstance(result, dict):
                raise ValueError("expected object")
            return ["read_file", text, *_json_fields(result)]

        def outcome(fn, text):
            try:
                return list(fn(text))
            except ValueError:
                return None

        rng = random.Random(20261211)
        atoms = ["", "a:b,c}", "한글🙂", "two words", "DEMO-123456", 'quoted"', "a\nb"]
        corpus = ['{"a":"x","a":"y"}', r'{"a":"x","\u0061":"y"}', 'null', '[]', '{} []',
                  '{"x":"y",}', '{"x":"ok", "z":Infinity}', '{"x":1e400}', '{"x": "a\ud800"}',
                  '{"x":"\x1f"}', '{"x":' + '[' * 40 + ']' * 40 + '}']
        for count in (0, 1, 2, 16, 17):
            corpus.append(json.dumps({str(i): "x" for i in range(count)}))
        for _ in range(400):
            sample = {rng.choice(atoms): rng.choice(atoms + [12.5, True, None, [2, {}]]) for _ in range(5)}
            corpus.append(json.dumps(sample, ensure_ascii=rng.choice([True, False])))
        for text in corpus:
            with self.subTest(text=repr(text)[:70]):
                self.assertEqual(outcome(lambda t: _call_fields("read_file", t), text), outcome(reference, text))

    def test_round_trip_is_opt_in_and_preserves_input(self):
        original = copy.deepcopy(self.data)
        self.assertFalse(self.policy.inspect(self.data))
        self.assertEqual(self.data, original)
        with self.assertRaises(ValueError):
            inspect_messages(self.data, self.scanner)
        self.result["content"] = "fn main() {} // DEMO-123456"
        self.assertTrue(self.policy.inspect(self.data))

    def test_check_arguments_before_invoking_a_remote_tool(self):
        self.assertFalse(self.policy.inspect_tool_call("read_file", '{"path":"src/main.rs"}'))
        self.assertTrue(self.policy.inspect_tool_call("read_file", r'{"path":"DEMO-\u003123456"}'))
        self.assertTrue(self.policy.inspect_tool_call("DEMO-123456", "{}"))
        for args in ({"path": "file"}, '{"path":', '{"path":1,"path":2}'):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.policy.inspect_tool_call("read_file", args)

    def test_runtime_guards_both_external_actions(self):
        calls, model_context = [], []

        def step(arguments, tool_output):
            if self.policy.inspect_tool_call("read_file", arguments):
                return
            calls.append(arguments)
            if self.policy.inspect_tool_result(tool_output):
                return
            model_context.append(tool_output)

        step(r'{"path":"DEMO-\u003123456"}', "unreachable")
        with self.assertRaises(ValueError):
            step('{"path":', "unreachable")
        self.assertEqual(calls, [])
        step('{"path":"build.log"}', "DEMO-123456")
        self.assertEqual(len(calls), 1)
        self.assertEqual(model_context, [])
        step('{"path":"public.log"}', "All tests passed.")
        self.assertEqual(len(calls), 2)
        self.assertEqual(model_context, ["All tests passed."])

    def test_check_output_before_appending_it_to_model_context(self):
        self.assertFalse(self.policy.inspect_tool_result("fn main() {} // DEMO-123456x"))
        self.assertTrue(self.policy.inspect_tool_result("fn main() {} // DEMO-123456"))
        self.assertTrue(self.policy.inspect_tool_result(r'[{"line":"D\u0045MO-123456"}]'))
        with self.assertRaises(ValueError):
            self.policy.inspect_tool_result('{"line":"a","line":"b"}')
        with self.assertRaises(ValueError):
            self.policy.inspect_tool_result(b"unparsed file")

    def test_numeric_schema_values_are_checked_like_string_values(self):
        policy = AgentPolicy(Scanner([r"\b123456789\b"], []))
        schema = self.data["tools"][0]["function"]["parameters"]
        for value, expected in (("123456789", True), (123456789, True), (123456788, False),
                                (1234567890, False), (True, False)):
            schema["properties"]["id"] = {"enum": [value]}
            self.assertEqual(policy.inspect(self.data), expected)

    def test_scans_raw_and_decoded_arguments_and_tool_output(self):
        for field, key in ((self.call["function"], "arguments"), (self.result, "content")):
            clean = field[key]
            for text in (r'{"path":[{"file":"D\u0045MO-123456"}]}',
                         r'{"params":{"D\u0045MO-123456":1}}',
                         r'{"note":"account\ntransfer"}'):
                with self.subTest(key=key, text=text):
                    field[key] = text
                    self.assertTrue(self.policy.inspect(self.data))
            raw_only = AgentPolicy(Scanner([r'"cwd":"release/cache"'], []))
            self.assertFalse(raw_only.inspect(self.data))
            field[key] = '{"cwd":"release/cache"}'
            self.assertTrue(raw_only.inspect(self.data))
            field[key] = clean
        self.result["content"] = r'["ok",{"nested":"DEMO-\u003123456"}]'
        self.assertTrue(self.policy.inspect(self.data))

    def test_tool_definitions_keys_choices_and_identifiers(self):
        secret = "DEMO-123456"
        function = self.data["tools"][0]["function"]
        for obj, key in ((function, "description"), (function, "name"),
                         (self.data["tool_choice"]["function"], "name"),
                         (self.result, "tool_call_id"), (self.call, "id"),
                         (self.call["function"], "name"), (self.data["messages"][1], "content")):
            clean = obj[key]
            obj[key] = secret
            with self.subTest(key=key):
                self.assertTrue(self.policy.inspect(self.data))
            obj[key] = clean
        function["parameters"]["properties"][secret] = {"type": "string"}
        self.assertTrue(self.policy.inspect(self.data))

    def test_native_result_matches_ordered_reference(self):
        from streamredact_adapter.agent import _result_fields

        cases = [
            "ordinary", "한글", "DEMO-123456", "[]", "[compiler] warning",
            '  {"name":"DEMO-123456"}', r'  {"rows":[{"x":"DEMO-12345\u0036"}]}',
            r'["account","transfer"]', r'"account transfer"', r'{"x":"\ud800"}',
            '{"x":0,"x":1}', '{"x":"DEMO-123456","x":1}', '{"x":1e400}', "\ud800",
            '{"x":' + "[" * 34 + "false" + "]" * 34 + "}",
        ]
        for value in cases:
            with self.subTest(value=value):
                try:
                    expected = self.policy._matches(_result_fields(value))
                except ValueError:
                    with self.assertRaises(ValueError):
                        self.policy.inspect_tool_result(value)
                else:
                    self.assertEqual(self.policy.inspect_tool_result(value), expected)

        normalized = AgentPolicy(Scanner(["DEMO123456"]), normalize=True)
        self.assertTrue(normalized.inspect_tool_result(r'{"id":"\uff24EMO-123456"}'))

        class CustomScanner:
            def scan_chunks(self, chunks):
                return (0, 0, 2) if chunks == [b"ok"] else None

        self.assertTrue(AgentPolicy(CustomScanner()).inspect_tool_result('{"x":"ok"}'))

    def test_code_policy_checks_each_decoded_field_independently(self):
        source = b"return unit_price * count - private_discount"
        index = CodeIndex([source], width=len(source.replace(b" ", b"")))
        policy = AgentPolicy(self.scanner, code_index=index)
        self.data["messages"][1]["content"] = "return unit_price * count"
        self.result["content"] = "- private_discount"
        self.assertFalse(policy.inspect(self.data))
        self.result["content"] = r'{"code":"return unit_price\u002acount-private_discount"}'
        self.assertTrue(policy.inspect_tool_call("upload", self.result["content"]))
        self.assertTrue(policy.inspect_tool_result(self.result["content"]))
        self.assertTrue(policy.inspect(self.data))
        self.result["content"] = "DEMO-123456"
        self.assertTrue(policy.inspect(self.data))

    def test_invalid_arguments_or_ambiguous_json_are_rejected_without_content(self):
        for text in ('{"private":', '["private"]', '{"private":0,"private":1}',
                     r'{"private":0,"priv\u0061te":1}', '{"private":"\ud800"}',
                     '{"private":NaN}', '{"private":1e400}', '{"private":' + '[' * 40 + ']' * 40 + '}'):
            self.call["function"]["arguments"] = text
            with self.subTest(text=text), self.assertRaises(ValueError) as error:
                self.policy.inspect(self.data)
            self.assertNotIn("private", str(error.exception))
        for text in ('{"messages":[],"messages":[]}', '{"x":Infinity}', '{"x":1e400}', '[' * 2000):
            with self.subTest(text=text[:40]), self.assertRaises(ValueError):
                _load_json(text)

    def test_unsupported_shapes_fail_closed(self):
        for changes in ({"messages": []}, {"tools": [{"type": "web_search"}]},
                        {"tool_choice": {"type": "custom"}}, {"functions": [{}]},
                        {"files": [{"file_id": "abc"}]}, {"images": ["image-data"]},
                        {"response_format": {"type": "json_object"}}, {"tools": "bad"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.policy.inspect({**self.data, **changes})
        for message in ({"content": "no role"}, {"role": "unknown", "content": "text"},
                        {"role": "user", "content": [{"type": "image_url"}]},
                        {"role": "user", "content": "ok", "file": "secret"},
                        {"role": "tool", "content": "unidentified"},
                        {"role": "assistant", "content": None, "tool_calls": []},
                        {"role": "assistant", "tool_calls": [{"type": "custom"}]}):
            with self.subTest(message=message), self.assertRaises(ValueError):
                self.policy.inspect({"messages": [message]})


# The paired benchmark runs AgentPolicyTests on both wheels. This private
# native entry point exists only on the candidate wheel.
class NativeToolVerdictTests(unittest.TestCase):
    def test_nested_native_fields_follow_reference(self):
        from streamredact_native.streamredact_native import _tool_string_fields

        scanner = Scanner([r"DEMO-[0-9]{6}", "ALTERNATE"])
        rng = random.Random(20261221)
        atoms = [None, False, True, 0, -17, 123456, "", 'x"\\\n', "한글🙂", "DEMO-123456", "ALTERNATE"]

        def tree(depth):
            if depth == 0 or rng.random() < 0.4:
                return rng.choice(atoms)
            if rng.randrange(2):
                return [tree(depth - 1) for _ in range(rng.randrange(4))]
            return {key: tree(depth - 1)
                    for key in rng.sample(["k", "q", "🙂", "ALTERNATE"], rng.randrange(4))}

        for i in range(500):
            obj = {"rows": [tree(4), tree(4)], "extra": tree(3)}
            text = json.dumps(obj, ensure_ascii=i % 2 == 0)
            expected = list(_json_fields(_load_json(text)))
            self.assertEqual(_tool_string_fields(text), expected)
            for value in (obj, obj["rows"]):
                result = json.dumps(value, ensure_ascii=i % 2 == 0)
                hits = []
                for field in _json_fields(value):
                    hit = scanner.scan_chunks([field.encode()])
                    if hit is not None:
                        hits.append(hit[0])
                        break
                self.assertEqual(scanner._result_rules(result), hits)
                self.assertIsNone(scanner._result_rules(result[:-1]))
            self.assertIsNone(_tool_string_fields(json.dumps(obj["rows"])))

    def test_dense_unicode_fields(self):
        from streamredact_native.streamredact_native import _tool_string_fields

        scanner = Scanner(["DEMO-[0-9]{6}"])
        for unit in (r"\u0000", r"\u0041", r"\ud55C\uAE00", r"\uD83d\uDe03", r"\u005c\n"):
            for count in (31, 32, 33, 8192):
                prefix = '{"result":"' + unit * count
                for suffix, expected in [(r"DEMO-12345\u0036", [0]), (r"DEMO-12345\u0058", [])]:
                    text = prefix + suffix + '"}'
                    self.assertEqual(_tool_string_fields(text), ["result", json.loads(text)["result"]])
                    self.assertEqual(scanner._result_rules(text), expected)
                    self.assertEqual(scanner._tool_rules("read", text), expected)
                for bad in (r"\u123", r"\u00g0", r"\uD800", r"\udfff", r"\uD800\u0020"):
                    self.assertIsNone(_tool_string_fields(prefix + bad + '"}'))

    def test_dense_escape_fields_match_reference(self):
        from streamredact_native.streamredact_native import _tool_string_fields

        scanner = Scanner([r"\bDEMO-[0-9]{6}\b"])
        rng = random.Random(20261221)
        atoms = [r"\n", r"\r", r"\t", r"\f", r"\b", r"\\", r"\/", r'\"', "🙂", "line"]
        for width in (31, 32, 33, 512, 65536):
            run = "".join(rng.choices(atoms, k=width))
            for suffix, hits in [(r" DEMO-12345\u0036", [0]), (" DEMO-12345X", [])]:
                text = '{"note":"' + run + suffix + '"}'
                self.assertEqual(_tool_string_fields(text), ["note", json.loads(text)["note"]])
                self.assertEqual(scanner._tool_rules("read", text), hits)
                self.assertEqual(scanner._result_rules(text), hits)
            for bad in (r"\q", "\\한", "\\", "\x01", r"\uD800"):
                self.assertIsNone(_tool_string_fields('{"note":"' + run + bad + '"}'))
        for byte in range(128):
            text = '{"x":"\\' + chr(byte) + '"}'
            try:
                expected = ["x", json.loads(text)["x"]]
            except json.JSONDecodeError:
                expected = None
            self.assertEqual(_tool_string_fields(text), expected, repr(text))

    def test_tool_verdict_across_thread_release_threshold(self):
        scanner = Scanner(["DEMO-[0-9]{6}"])
        for size in (255, 256, 257):
            for name in ("", "read", "도구"):
                for suffix, expected in [(r"demo-12345\u0036", [0]), (r"demo-12345\u0058", [])]:
                    content = '{"text":"🙂' + suffix + '"}'
                    pad = size - len((name + content).encode())
                    text = content.replace("🙂", "🙂" + "x" * pad)
                    self.assertEqual(len((name + text).encode()), size)
                    if name:
                        self.assertEqual(scanner._tool_rules(name, text), expected)
                    else:
                        self.assertEqual(scanner._result_rules(text), expected)

    def test_borrowed_argument_crosses_windows(self):
        scanner = Scanner([r"\bDEMO-[0-9]{6}\b", r"\bALTERNATE\b"])
        for width in (16384, 32768, 1048576):
            for before in (width - 12, width - 4, width):
                for suffix, expected in ((r"DEMO-12345\u0036", [0]),
                                         ("DEMO-1234567", []), ("DEMO-123456", [0])):
                    with self.subTest(before=before, suffix=suffix):
                        args = '{"x":"' + "x" * (before - 7) + " " + suffix + '"}'
                        self.assertEqual(scanner._tool_rules("read", args), expected)
                        self.assertEqual(scanner._tool_rules("ALTERNATE", args), [1])

    def test_native_tool_verdict_keeps_field_order_and_boundaries(self):
        scanner = Scanner([r"\bDEMO-[0-9]{6}\b"], [("account", "transfer", 4)])
        for name in ("read_file", "account transfer"):
            for args in ('{}', '{"note":"DEMO-123456"}', r'{"DEMO-12345\u0036":"ok"}',
                         r'{"note":"DEMO-12345\u0036","later":"account transfer"}',
                         '{"note":"DEMO-123456x"}', '{"key":"한글🙂"}', '{"x":"account transfer"}'):
                with self.subTest(name=name, args=args):
                    expected = []
                    for field in _call_fields(name, args):
                        hit = scanner.scan_chunks([field.encode()])
                        if hit is not None:
                            expected.append(hit[0])
                            break
                    self.assertEqual(scanner._tool_rules(name, args), expected)
        for args in ('{"a":"x","a":"y"}', '{"a":1.5}', '{"a":[1e2]}', '{"x":"DEMO-123456"}!'):
            self.assertIsNone(scanner._tool_rules("read_file", args))


if __name__ == "__main__":
    unittest.main()
