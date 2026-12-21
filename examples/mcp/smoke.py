"""Exercise a built relay against a synthetic loopback MCP server."""
import http.client
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


class Logs(BaseHTTPRequestHandler):
    requests = []

    def do_POST(self):
        self.requests.append(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b'data: {"jsonrpc":"2.0","id":1,"result":{"content":'
                         b'[{"type":"text","text":"example DEMO-123456"}]}}\r\n\r\n')


def call(value):
    body = json.dumps({"jsonrpc": "2.0", "method": "tools/call", "id": 1,
                       "params": {"name": "logs", "arguments": {"q": value}}}).encode()
    client = http.client.HTTPConnection("127.0.0.1", 8787, timeout=3)
    try:
        client.request("POST", "/mcp", body, {"Content-Type": "application/json",
                                             "Accept": "application/json, text/event-stream"})
        response = client.getresponse()
        return response.status, response.read(), body
    finally:
        client.close()


def main():
    with HTTPServer(("127.0.0.1", 0), Logs) as upstream:
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        with subprocess.Popen([sys.argv[1], "-policy", Path(__file__).with_name("policy.json"),
                               "-upstream", f"http://127.0.0.1:{upstream.server_port}/mcp"]) as proc:
            try:
                for _ in range(100):
                    if proc.poll() is not None:
                        raise RuntimeError("relay failed to start")
                    try:
                        status, data, _ = call("DEMO-123456")
                        break
                    except ConnectionRefusedError:
                        time.sleep(0.02)
                else:
                    raise RuntimeError("relay startup timeout")
                assert status == 403 and not data and not Logs.requests
                status, data, raw = call("safe")
                assert status == 200 and Logs.requests == [raw]
                assert json.loads(data)["result"]["content"][0]["text"] == "example [REDACTED]"
                print("Denied 0 requests forwarded, 0 bytes. Allowed 1 unchanged request, 1 masked reply.")
            finally:
                proc.terminate()
                upstream.shutdown()


if __name__ == "__main__":
    main()
