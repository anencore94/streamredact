"""Synthetic loopback witness and load client. No external traffic."""
from concurrent.futures import ThreadPoolExecutor
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
from threading import Lock
import time

ROUTE = "/v1/chat/completions"
lock = Lock()
counts = [0, 0, 0]


class Witness(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        data = json.dumps(counts).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        with lock:
            counts[0] += 1
            counts[1] += len(raw)
            if self.headers.get("Authorization") != "Bearer test-upstream" or self.path != ROUTE:
                counts[2] += 1
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')


def snapshot():
    conn = http.client.HTTPConnection("127.0.0.1", 9080, timeout=5)
    conn.request("GET", "/")
    return json.loads(conn.getresponse().read())


def send(value, expected, token="test-client", path=ROUTE):
    raw = json.dumps({"model": "demo", "messages": [{"role": "user", "content": value}]}).encode()
    raw = raw.replace(b"secret", b"secr\\u0065t")
    conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=10)
    conn.request("POST", path, raw, {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    response = conn.getresponse()
    response.read()
    conn.close()
    if response.status != expected:
        raise RuntimeError((response.status, expected))
    return len(raw) if expected == 200 else 0


def run(phase, n):
    if phase in ("invalid", "new"):
        for _ in range(150):
            if phase in Path("/rules/policy.json").read_text():
                break
            time.sleep(1)
        else:
            raise RuntimeError("No ConfigMap projection")
        time.sleep(2)
    denied = "new-secret" if phase in ("new", "restart") else "old-secret"
    allowed = "old-secret" if denied == "new-secret" else "new-secret"
    before = snapshot()
    send("public", 401, "wrong")
    send("public", 404, path="/bypass")
    start = time.monotonic()

    def case(i):
        prefix = "x" * (1024, 16384, 65536)[i % 3]
        return send(prefix + denied, 400) if i % 2 else send(prefix + allowed, 200)

    with ThreadPoolExecutor(12) as pool:
        total = sum(pool.map(case, range(n)))
    elapsed = time.monotonic() - start
    delta = [b - a for a, b in zip(before, snapshot())]
    if delta != [(n + 1) // 2, total, 0]:
        raise RuntimeError((delta, total))
    print(phase, n, "requests", delta, "provider calls/bytes/auth errors",
          round(n / elapsed, 1), "req/s", "blocked provider bytes 0")


if __name__ == "__main__":
    if sys.argv[1] == "server":
        ThreadingHTTPServer(("127.0.0.1", 9080), Witness).serve_forever()
    else:
        run(sys.argv[1], int(sys.argv[2]))
