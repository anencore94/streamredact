"""Run on a disposable Linux Docker host with the checkout wheel installed."""
from pathlib import Path
import subprocess
import sys
import time
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import forwarder  # noqa: E402
from test_logs_forwarder import RecordingHandler, RecordingServer, request, start_server  # noqa: E402


class Agents(unittest.TestCase):
    def run_container(self, image, config, args):
        container = subprocess.check_output([
            "docker", "run", "-d", "--network", "host",
            "-v", f"{HERE / config}:/config:ro", image, *args,
        ], text=True).strip()
        self.addCleanup(subprocess.run, ["docker", "rm", "-f", container], check=True)
        self.addCleanup(subprocess.run, ["docker", "logs", "--tail", "20", container])

    def serve(self, server):
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        start_server(server)

    def test_exporters(self):
        host = "127.0.0.1"
        witness = RecordingServer((host, 0), RecordingHandler)
        self.serve(witness)
        url = f"http://{host}:{witness.server_port}"
        self.serve(forwarder.LogsForwarderServer(
            (host, 4319), forwarder.Scanner([forwarder.DEFAULT_PATTERN], []),
            forwarder.parse_loopback_upstream(url + "/otlp"),
            forwarder.parse_loopback_upstream(url + "/fluent"),
        ))
        self.run_container("otel/opentelemetry-collector:0.142.0", "otel-collector.yaml",
                           ["--config=/config"])
        self.run_container("fluent/fluent-bit:4.2.0", "fluent-bit.conf", ["-c", "/config"])
        for _ in range(60):
            try:
                status, _, _ = request(
                    4318, "POST", "/v1/logs",
                    b'{"resourceLogs":[{"scopeLogs":[{"logRecords":[{"body":{"stringValue":"log DEMO-123456"}}]}]}]}',
                    {"Content-Type": "application/json"})
            except OSError:
                time.sleep(0.25)
            else:
                self.assertEqual(status, 200)
                break
        else:
            self.fail("Collector did not start")
        for _ in range(60):
            if {r["path"] for r in witness.requests} == {"/otlp", "/fluent"}:
                break
            time.sleep(0.25)
        self.assertEqual({r["path"] for r in witness.requests}, {"/otlp", "/fluent"})
        for r in witness.requests:
            self.assertNotIn(b"DEMO-123456", r["body"])
            self.assertIn(b"[REDACTED]", r["body"])
        print("Verified masked batches from both exporters")


if __name__ == "__main__":
    unittest.main()
