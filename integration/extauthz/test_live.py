"""Observe complete upstream traffic through a local, real Envoy process."""
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import unittest

HERE = Path(__file__).resolve().parent


def ready(port):
    for _ in range(150):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"No listener on port {port}")


class Live(unittest.TestCase):
    def test_filter(self):
        observed = []

        class Witness(BaseHTTPRequestHandler):
            def do_POST(self):
                observed.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

        with HTTPServer(("127.0.0.1", 19092), Witness) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                self.exercise(observed)
            finally:
                server.shutdown()

    def exercise(self, observed):
        def send(body, **headers):
            c = http.client.HTTPConnection("127.0.0.1", 19090, timeout=8)
            try:
                c.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json", **headers})
                response = c.getresponse()
                response.read()
                return response.status
            finally:
                c.close()

        ready(19090)
        public = b'{"messages":[{"content":"public"}]}'
        with subprocess.Popen([BINARY, "-policy", str(HERE / "policy.json")]) as guard:
            try:
                ready(19091)
                self.assertEqual(send(public), 200)
                self.assertEqual(observed, [public])
                for raw in (b'{"v":"DEMO-12345\\u0036"}', b'{"k":0,"k":1}', b'{}x',
                            b'{"v":"' + b'x' * 900000 + b'DEMO-123456"}'):
                    self.assertEqual(send(raw), 403)
                self.assertEqual(send(public, **{"Content-Encoding": "gzip"}), 403)
                self.assertEqual(send(b'"' + b'x' * (1 << 20) + b'"'), 413)
            finally:
                guard.terminate()
        self.assertIn(send(public), (403, 500, 503))
        self.assertEqual(observed, [public])
        print("Envoy provider calls 1, allowed bytes", len(public), "blocked bytes 0")


if __name__ == "__main__":
    BINARY = sys.argv.pop(1)
    unittest.main()
