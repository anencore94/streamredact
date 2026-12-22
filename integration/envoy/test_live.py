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
                raw = b'{"content":"ticket DEMO-12345\\u0036"}'
                if b"unsafe" in observed[-1]:
                    raw = b'{"DEMO-123456":42}'
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("ETag", '"original"')
                self.end_headers()
                self.wfile.write(raw)

        with HTTPServer(("127.0.0.1", 18080), Witness) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                self.exercise(observed)
            finally:
                server.shutdown()

    def exercise(self, observed):
        def send(body, **headers):
            c = http.client.HTTPConnection("127.0.0.1", 10000, timeout=8)
            try:
                c.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json", **headers})
                response = c.getresponse()
                self.assertNotEqual(response.getheader("content-length"), "", "invalid empty length")
                data = response.read()
                self.assertNotIn(b"DEMO-", data)
                if response.status == 200:
                    if b"unsafe" in body:
                        self.assertIn(b"blocked", data)
                    else:
                        self.assertEqual(data, b'{"content":"ticket [REDACTED]"}')
                    self.assertIsNone(response.getheader("etag"))
                return response.status
            finally:
                c.close()

        ready(10000)
        public = b'{"messages":[{"content":"public"}]}'
        with subprocess.Popen([BINARY, "-policy", str(HERE / "policy.json")]) as guard:
            try:
                ready(50051)
                self.assertEqual(send(public), 200)
                self.assertEqual(observed, [public])
                unsafe = b'{"query":"unsafe"}'
                self.assertIn(send(unsafe), (200, 502))
                for raw in (b'{"v":"DEMO-12345\\u0036"}', b'{"k":0,"k":1}',
                            b'{"v":"' + b'x' * 900000 + b' DEMO-123456"}'):
                    self.assertEqual(send(raw), 400 if raw.startswith(b'{"k":') else 403)
                self.assertEqual(send(b'{}x'), 400)
                self.assertEqual(send(public, **{"Content-Type": "application/octet-stream"}), 415)
                self.assertEqual(send(public, **{"Content-Encoding": "gzip"}), 415)
                # The processor can reject the declared length before upload.
                # Read that decision before racing the connection close.
                c = http.client.HTTPConnection("127.0.0.1", 10000, timeout=8)
                try:
                    c.putrequest("POST", "/v1/chat/completions")
                    c.putheader("Content-Type", "application/json")
                    c.putheader("Content-Length", str((4 << 20) + 2))
                    c.endheaders()
                    self.assertEqual(c.getresponse().status, 413)
                finally:
                    c.close()
            finally:
                guard.terminate()
        self.assertIn(send(public), (403, 500, 503))
        self.assertEqual(observed, [public, unsafe])
        print("Envoy provider calls 2, allowed bytes", len(public) + len(unsafe), "blocked bytes 0")


if __name__ == "__main__":
    BINARY = sys.argv.pop(1)
    unittest.main()
