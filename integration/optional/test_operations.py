"""Exercise the standalone gateway with a rotating policy and real OTLP protobuf."""
import asyncio
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

import httpx
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from streamredact_adapter.gateway import create_gateway
from streamredact_adapter.operations import GatewayMetrics, PolicyFile, otlp_provider

OPTIONS = dict(gateway="litellm", base_url="https://gateway.test", model="demo",
               token="upstream", client_token="local", inspect_output=True, reload_seconds=0.1)


class Operations(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "policy.json"
        self.publish("private-old")
        self.reader = InMemoryMetricReader()
        self.provider = MeterProvider(metric_readers=[self.reader])
        self.addCleanup(self.provider.shutdown)
        self.meter = self.provider.get_meter("test")
        self.metrics = GatewayMetrics(self.meter, "chat")

    def publish(self, pattern):
        new = self.path.with_suffix(".tmp")
        new.write_text(json.dumps({"dlp_patterns": [pattern]}))
        new.replace(self.path)

    def points(self, name):
        data = self.reader.get_metrics_data()
        return [p for r in data.resource_metrics for s in r.scope_metrics
                for m in s.metrics if m.name.endswith(name) for p in m.data.data_points]

    def test_incompatible_exporter_stops_startup(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from streamredact_adapter.gateway import main
        argv = ["gateway", "--gateway", "litellm", "--base-url", "http://localhost:9000",
                "--model", "demo", "--policy", str(self.path),
                "--otlp-metrics-endpoint", "http://localhost:4318/v1/metrics"]
        with patch("sys.argv", argv), redirect_stderr(StringIO()) as err, self.assertRaises(SystemExit):
            with patch("streamredact_adapter.operations.otlp_provider", side_effect=ImportError):
                main()
        self.assertIn("without xds-protos", err.getvalue())

    def test_approval_cannot_reload(self):
        from unittest.mock import patch
        from contextlib import redirect_stderr
        from io import StringIO
        from streamredact_adapter.gateway import main
        argv = ["gateway", "--gateway", "litellm", "--base-url", "http://localhost:9000",
                "--model", "demo", "--policy", str(self.path), "--approval", "approval.json",
                "--reload-seconds", "1"]
        with patch("sys.argv", argv), redirect_stderr(StringIO()) as err, self.assertRaises(SystemExit):
            main()
        self.assertIn("cannot be hot reloaded", err.getvalue())

    async def test_repeated_bad_version_is_throttled_but_rename_is_immediate(self):
        from streamredact_adapter.rules import load_agent_policy
        file = PolicyFile(self.path, "demo", "chat")
        original = file.current
        self.publish("a*")
        with patch("streamredact_adapter.operations.load_agent_policy", wraps=load_agent_policy) as loader:
            await file.refresh()
            await file.refresh()
            self.assertEqual(loader.call_count, 1)
            self.assertIs(file.current, original)
            self.publish("private-new")
            await file.refresh()
            self.assertEqual(loader.call_count, 2)
            self.assertIsNot(file.current, original)

    async def test_bad_updates_preserve_last_good_and_recover(self):
        file = PolicyFile(self.path, "demo", "chat")
        original = file.current
        await file.refresh(self.metrics)
        for invalid in ('{"dlp_patterns":["x"],"dlp_patterns":[]}', '{}', '{"dlp_patterns":["a*"]}'):
            self.path.write_text(invalid)
            await file.refresh(self.metrics)
            self.assertIs(file.current, original)
        self.path.unlink()
        await file.refresh(self.metrics)
        self.assertIs(file.current, original)
        self.publish("private-new")
        await file.refresh(self.metrics)
        self.assertIsNot(file.current, original)
        self.assertEqual({p.attributes["outcome"]: p.value for p in self.points("reloads")},
                         {"applied": 1, "rejected": 4})

    async def test_policy_is_pinned_through_reply_and_denial_never_connects(self):
        calls = []
        entered, resume = asyncio.Event(), asyncio.Event()

        async def target(request):
            calls.append(request.content)
            entered.set()
            await resume.wait()
            reply = {"choices": [{"index": 0, "finish_reason": "stop",
                                  "message": {"role": "assistant", "content": "private-old"}}]}
            return httpx.Response(200, headers={"content-type": "application/json"},
                                  stream=httpx.ByteStream(json.dumps(reply).encode()))

        with patch("httpx.AsyncHTTPTransport", return_value=httpx.MockTransport(target)):
            app = create_gateway(self.path, **OPTIONS, meter=self.meter)
        queue, events = asyncio.Queue(), asyncio.Queue()
        lifespan = asyncio.create_task(app({"type": "lifespan"}, queue.get, events.put))
        await queue.put({"type": "lifespan.startup"})
        self.assertEqual((await events.get())["type"], "lifespan.startup.complete")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://demo") as client:
                async def post(text):
                    return await client.post("/v1/chat/completions", headers={"authorization": "Bearer local"},
                                             json={"model": "demo", "messages": [{"role": "user", "content": text}]})
                self.assertEqual((await post("private-old")).status_code, 400)
                self.assertFalse(calls)
                pending = asyncio.create_task(post("public"))
                await asyncio.wait_for(entered.wait(), 3)
                self.publish("private-new")
                for _ in range(100):
                    if self.points("reloads"):
                        break
                    await asyncio.sleep(0.03)
                self.assertEqual(self.points("reloads")[0].attributes["outcome"], "applied")
                self.assertEqual((await post("private-new")).status_code, 400)
                self.assertEqual(len(calls), 1)
                resume.set()
                self.assertEqual((await pending).status_code, 403)
                self.assertEqual((await post("private-old")).status_code, 200)
                self.assertEqual(len(calls), 2)
                self.assertEqual({p.attributes["outcome"]: p.value for p in self.points("decisions")},
                                 {"deny": 2, "allow": 2})
                self.assertEqual(sum(p.count for p in self.points("duration")), 4)
        finally:
            resume.set()
            await queue.put({"type": "lifespan.shutdown"})
            await asyncio.wait_for(lifespan, 3)
            self.assertEqual((await events.get())["type"], "lifespan.shutdown.complete")

    def test_invalid_initial_policy_and_intervals(self):
        for value in (0, -1, True, 0.01, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                create_gateway(self.path, **{**OPTIONS, "reload_seconds": value})
        self.path.write_text("{}")
        with self.assertRaises(ValueError):
            create_gateway(self.path, **OPTIONS)

    def test_real_otlp_export(self):
        received = []

        class Sink(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append((self.path, self.rfile.read(int(self.headers["content-length"]))))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Sink) as server:
            thread = Thread(target=server.serve_forever, args=(0.02,))
            thread.start()
            try:
                provider = otlp_provider(f"http://127.0.0.1:{server.server_port}/v1/metrics")
                try:
                    metrics = GatewayMetrics(provider.get_meter("test"), "chat")
                    metrics.decision("deny", 0.001)
                    metrics.reload("rejected")
                    provider.force_flush()
                finally:
                    provider.shutdown()
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(received[0][0], "/v1/metrics")
        data = ExportMetricsServiceRequest.FromString(received[0][1])
        instruments = [m for r in data.resource_metrics for s in r.scope_metrics for m in s.metrics]
        self.assertEqual(len(instruments), 3)
        for m in instruments:
            for point in getattr(m, m.WhichOneof("data")).data_points:
                self.assertEqual({a.key for a in point.attributes}, {"protocol", "outcome"})

    def test_reject_remote_plaintext_and_embedded_credentials(self):
        for url in ("http://example.org/v1/metrics", "https://x:y@example.org/m", "https://example.org"):
            with self.assertRaises(ValueError):
                otlp_provider(url)


if __name__ == "__main__":
    unittest.main()
