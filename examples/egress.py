"""Final HTTP body gate for a trusted producer with one string at $.note."""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from threading import Thread

from streamredact import Scanner

POLICY = Scanner([r"DEMO-[0-9]{6}\b"])
LIMIT = 1 << 20


def prepare(body: bytes, *, action: str) -> bytes:
    """Stage a bounded JSON document. Only $.note is in policy scope."""
    if type(body) is not bytes or len(body) > LIMIT or action not in ("block", "mask"):
        raise ValueError("Invalid input or action")
    staged = BytesIO()
    fields, hits = POLICY.redact_json(BytesIO(body), staged, ["$.note"], replacement="[ID]")
    if fields != 1:
        raise ValueError("Expected one note")
    if action == "block" and hits:
        raise PermissionError("Restricted note")
    return staged.getvalue() if hits else body


def post(address, body, *, action):
    # Local demo only. No connection, headers or body before the verdict.
    approved = prepare(body, action=action)
    conn = HTTPConnection(*address, timeout=3)
    try:
        conn.request("POST", "/events", body=approved, headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        response.read()
        if response.status != 204:
            raise RuntimeError("Unexpected response")
    finally:
        conn.close()


def main():
    connections = []
    received = []

    class Sink(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            connections.append(True)

        def do_POST(self):
            received.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Sink) as server:
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            address = server.server_address
            private = br'{"cost":1.00, "note":"ticket DEMO\u002D123456"}'
            try:
                post(address, private, action="block")
            except PermissionError:
                if connections or received:
                    raise RuntimeError("Denied request reached the sink")
            else:
                raise RuntimeError("Expected denial")
            print("block  0 connections, 0 requests, 0 body bytes")
            post(address, private, action="mask")
            clean = br'{"cost":1.00, "note":"public"}'
            post(address, clean, action="block")
            if received != [br'{"cost":1.00, "note":"ticket [ID]"}', clean]:
                raise RuntimeError("Unexpected bytes or request count")
            print("mask  ", received[0].decode())
            print("allow ", received[1].decode())
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
