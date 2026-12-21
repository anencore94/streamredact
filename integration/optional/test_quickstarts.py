"""Run the public first-use examples from a trusted checkout against an installed wheel."""
import asyncio
import io
import json
import re
import runpy
import shlex
import subprocess
import sys
import tempfile
import unittest
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def run_local(*args, data=b""):
    with tempfile.TemporaryDirectory() as work:
        return subprocess.run(args, input=data, capture_output=True, check=True, cwd=work,
                              timeout=20).stdout


class Quickstarts(unittest.TestCase):
    def test_media_text(self):
        path = ROOT / "examples/streaming/media_text.py"
        output = run_local(sys.executable, "-I", str(path)).decode().splitlines()
        self.assertEqual(output, ['{"summary": "Screenshot: [ID] closed"}', 'Call: [ID] closed'])
        demo = runpy.run_path(str(path))
        for token, expected in [("DEMO-123456", "[ID]"), ("DEMO-1234567", "DEMO-1234567")]:
            for i in range(len(token) + 1):
                parts = ['한글🙂 "ticket"\n' + token[:i], token[i:] + " closed"]
                want = '한글🙂 "ticket"\n' + expected + " closed"
                self.assertEqual(json.loads(demo["ticket"](parts)), {"summary": want})
                events = [json.dumps({"final": False, "text": "discard this draft"})]
                events.extend(json.dumps({"final": True, "text": part}) for part in parts)
                frames = [json.loads(frame) for frame in demo["captions"](events)]
                self.assertTrue(all(set(frame) == {"delta"} for frame in frames))
                self.assertEqual("".join(frame["delta"] for frame in frames), want)
        with self.assertRaises(ValueError):
            list(demo["captions"](['{"final":"false","text":"draft"}']))

    def test_caption_output_before_end(self):
        captions = runpy.run_path(str(ROOT / "examples/streaming/media_text.py"))["captions"]
        consumed = []

        def events():
            for text in ("x" * 256 + " DEMO-12", "3456 closed"):
                consumed.append(text)
                yield json.dumps({"final": True, "text": text})

        frames = captions(events())
        first = json.loads(next(frames))["delta"]
        self.assertTrue(first)
        self.assertEqual(len(consumed), 1)
        self.assertEqual(first + "".join(json.loads(f)["delta"] for f in frames),
                         "x" * 256 + " [ID] closed")

    def test_python(self):
        for name in ("README.md", "bindings/python/README.md", "README.agent.md"):
            with self.subTest(guide=name):
                guide = (ROOT / name).read_text(encoding="utf-8")
                # Package docs ship with the candidate. Repository guides track PyPI
                # until all three wheels have been published and installed.
                expected = version("streamredact")
                if name == "bindings/python/README.md":
                    manifest = (ROOT / "bindings/python/pyproject.toml").read_text(encoding="utf-8")
                    expected = re.search(r'^version = "([^"]+)"$', manifest, re.M)[1]
                self.assertIn(f"pip install 'streamredact=={expected}'", guide)
                blocks = re.findall(r"^```python\n(.*?)^```$", guide, re.M | re.S)
                if name == "README.agent.md":
                    self.assertGreaterEqual(len(blocks), 2)
                    code = "\n".join(blocks[:2]) + "\nassert sent == [b'ticket DEMO-1234567 closed']"
                    expected = b""
                else:
                    code = blocks[0]
                    expected = b"ticket [ID] closed\n"
                self.assertEqual(run_local(sys.executable, "-I", "-c", code), expected)

    def test_agent_dispatch(self):
        guide = (ROOT / "README.md").read_text(encoding="utf-8")
        section = guide.split("## Try a coding agent locally", 1)[1].split("### ", 1)[0]
        code, = re.findall(r"^```python\n(.*?)^```$", section, re.M | re.S)
        self.assertEqual(run_local(sys.executable, "-I", "-c", code), b"Dispatched: read_file\n")

    def test_pipe(self):
        for name, expected in [("README.md", b"ticket  closed"),
                               ("bindings/python/README.md", b"ticket [ID] closed")]:
            with self.subTest(guide=name), tempfile.TemporaryDirectory() as work:
                guide = (ROOT / name).read_text(encoding="utf-8")
                example = next(line for line in guide.splitlines() if line.startswith("printf "))
                source, command = example.split(" | ")
                self.assertEqual(shlex.split(source), ["printf", "ticket DEMO-123456 closed"])
                cli, *args = shlex.split(command)
                self.assertEqual(cli, "streamredact")
                binary = Path(sys.executable).with_name(cli)
                for data, output, groups in [(b"ticket DEMO-123456 closed", expected, 1),
                                             (b"DEMO-1234567", b"DEMO-1234567", 0)]:
                    result = subprocess.run([binary, *args], input=data, capture_output=True,
                                            check=True, cwd=work, timeout=20)
                    self.assertEqual(result.stdout, output)
                    if name == "bindings/python/README.md":
                        self.assertEqual(json.loads(result.stderr), {"groups": groups})
                    else:
                        self.assertEqual(result.stderr, b"")

    def test_streaming_marker_covers_dense_fields_on_the_published_wheel(self):
        from streamredact import Redactor

        pattern = r"DEMO-[0-9]{6}\b"
        payload = b"DEMO-123456 " * 1001 + b"DEMO-1234567"
        expected = b"[ID] " * 1001 + b"DEMO-1234567"
        cli = Path(sys.executable).with_name("streamredact")
        self.assertEqual(run_local(cli, "redact", "--pattern", pattern,
                                   "--replacement", "[ID]", data=payload), expected)
        field = Redactor(patterns=[pattern], replacement=b"[ID]")
        chunks = (payload[i:i+17] for i in range(0, len(payload), 17))
        self.assertEqual(b"".join(field.push(c) for c in chunks) + field.finish(), expected)

    def test_model_strings(self):
        strings = runpy.run_path(str(ROOT / "examples/streaming/recipes.py"))["model_strings"]

        async def chunks(*parts):
            for part in parts:
                yield part

        async def verify():
            for value, expected in [
                ("한🙂x DEMO-123456!é", "한🙂x !é"),
                ("🙂DEMO-123456", "🙂"),
                ("DEMO-1234567🙂", "DEMO-1234567🙂"),
                ("한DEMO-123", "한DEMO-123"),
                ("", ""),
            ]:
                for i in range(len(value) + 1):
                    parts = chunks(value[:i], "", value[i:])
                    result = [text async for text in strings(parts)]
                    self.assertTrue(all(result))
                    self.assertEqual("".join(result), expected)

            async def live():
                yield "한🙂x" * 128
                self.assertTrue(output, "expected text before the next delta")
                yield "!"

            output = []
            async for text in strings(live()):
                output.append(text)
            self.assertEqual("".join(output), "한🙂x" * 128 + "!")

            async def interrupted():
                yield "prefix DEMO-12"
                raise ConnectionError

            output = []
            with self.assertRaises(ConnectionError):
                async for text in strings(interrupted()):
                    output.append(text)
            self.assertNotIn("DEMO", "".join(output))

        asyncio.run(verify())

    def test_log_pipe_drains_short_writes_and_eof(self):
        pipe = runpy.run_path(str(ROOT / "examples/streaming/recipes.py"))["log_pipe"]
        prefix = b"\x00" * (65536 - len(b"DEMO-12"))
        data = prefix + b"DEMO-123456\xffDEMO-1234567 DEMO-12"

        class ShortSink(io.BytesIO):
            def write(self, data):
                return super().write(data[:3])

        sink = ShortSink()
        pipe(io.BytesIO(data), sink)
        self.assertEqual(sink.getvalue(), prefix + b"\xffDEMO-1234567 DEMO-12")

    def test_log_pipe_stops_on_stalled_or_failed_io(self):
        pipe = runpy.run_path(str(ROOT / "examples/streaming/recipes.py"))["log_pipe"]

        class BrokenSink(io.BytesIO):
            calls = 0

            def write(self, data):
                self.calls += 1
                if self.calls > 2:
                    raise AssertionError("retried after a failed write")
                if self.calls == 1:
                    return super().write(data[:2])
                if isinstance(failure, Exception):
                    raise failure
                return failure

        for failure in [None, 0, -1, True, 65537, BrokenPipeError()]:
            with self.subTest(failure=failure):
                source = io.BytesIO(b"a" * 70000)
                sink = BrokenSink()
                with self.assertRaises(OSError):
                    pipe(source, sink)
                self.assertEqual(source.tell(), 65536)
                self.assertEqual(sink.getvalue(), b"aa")

        class StalledReader:
            parts = iter([b"DEMO-12", None, b"3456", b""])

            def read1(self, size):
                return next(self.parts)

        sink = io.BytesIO()
        with self.assertRaises(BlockingIOError):
            pipe(StalledReader(), sink)
        self.assertEqual(sink.getvalue(), b"")

    def test_recipes(self):
        output = run_local(sys.executable, "-I", ROOT / "examples/streaming/recipes.py")
        self.assertIn(b"0 calls, 0 bytes sent", output)
        self.assertIn(b"1 call, 12 bytes sent", output)
        self.assertTrue(output.endswith(b"5 examples passed\n"))


if __name__ == "__main__":
    unittest.main()
