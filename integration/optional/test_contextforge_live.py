"""Run a disposable ContextForge instance and an HTTP tool on loopback."""
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx


class Target(HTTPServer):
    connections = 0

    def get_request(self):
        conn = super().get_request()
        self.connections += 1
        return conn


class Tool(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        self.calls.append(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"message":"hello DEMO-123456"}')


def check(folder, server):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = Path(__file__).resolve().parents[2] / "examples/mcp/contextforge.yaml"
    env = dict(PATH=os.environ["PATH"], HOME=folder, ENVIRONMENT="development",
               PLUGINS_ENABLED="true", PLUGINS_CONFIG_FILE=str(config),
               PLUGINS_FAIL_ON_PLUGIN_ERROR="true", SSRF_ALLOW_LOCALHOST="true",
               DATABASE_URL="sqlite:///./gateway.db", JWT_SECRET_KEY=secrets.token_hex(32),
               AUTH_ENCRYPTION_SECRET=secrets.token_hex(32), IDENTITY_CLAIMS_SECRET=secrets.token_hex(32),
               DEFAULT_USER_PASSWORD="Aa1!" + secrets.token_hex(24), BASIC_AUTH_PASSWORD="Aa1!" + secrets.token_hex(24),
               PLATFORM_ADMIN_PASSWORD="Aa1!" + secrets.token_hex(24), LOG_LEVEL="WARNING")
    token = subprocess.check_output([sys.executable, "-m", "mcpgateway.utils.create_jwt_token",
                                     "-u", "admin@example.com", "--admin"], cwd=folder,
                                    env=env, text=True).strip().splitlines()[-1]
    with subprocess.Popen([sys.executable, "-I", str(Path(__file__).resolve()), "--serve", str(port)],
                          stdin=subprocess.PIPE, cwd=folder, env=env) as proc:
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=15, trust_env=False,
                              headers={"Authorization": "Bearer " + token}) as client:
                for _ in range(300):
                    if proc.poll() is not None:
                        raise RuntimeError("gateway exited")
                    try:
                        if client.get("/health").is_success:
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(0.2)
                else:
                    raise TimeoutError("gateway")
                tool = {"name": "logs", "url": f"http://127.0.0.1:{server.server_port}/",
                        "integration_type": "REST", "request_type": "POST",
                        "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}}}
                r = client.post("/tools", json={"tool": tool})
                assert r.is_success, (r.status_code, r.text[:350])
                prefix = '{"rows":[{"note":"' + "x" * 65536 + '"},{"note":"DEMO-12345'
                cases = [
                    ("DEMO-654321", False),
                    (prefix + r'\u0036"}]}', False),
                    (r'{"key":"a","\u006bey":"b"}', False),
                    ("safe", True),
                    (prefix + r'\u0058"}]}', True),
                ]
                for idx, (query, allowed) in enumerate(cases, 1):
                    before = server.connections, len(Tool.calls)
                    r = client.post("/rpc", json={"jsonrpc": "2.0", "method": "tools/call", "id": idx,
                                    "params": {"name": "logs", "arguments": {"q": query}}})
                    assert r.is_success and "DEMO-" not in r.text
                    if allowed:
                        assert len(Tool.calls) == before[1] + 1
                        assert json.loads(Tool.calls[-1])["q"] == query
                        assert "[REDACTED]" in r.text and "hello" in r.text
                    else:
                        assert (server.connections, len(Tool.calls)) == before
                        assert r.json()["error"]["data"]["plugin_error_code"] == "TOOL_DENIED"
        finally:
            proc.stdin.close()
            try:
                status = proc.wait(timeout=30)
                if status:
                    raise RuntimeError("gateway shutdown failed")
            except subprocess.TimeoutExpired:
                proc.kill()
                raise


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        import uvicorn

        gateway = uvicorn.Server(uvicorn.Config("mcpgateway.main:app", host="127.0.0.1",
                                               port=int(sys.argv[2]), log_level="warning"))

        def stop_on_eof():
            # Forked sandbox workers close sys.stdin during bootstrap. A
            # blocking buffered read holds its Python lock across fork.
            os.read(sys.stdin.fileno(), 1)
            gateway.should_exit = True

        threading.Thread(target=stop_on_eof, daemon=True).start()
        gateway.run()
        sys.exit(0)
    with tempfile.TemporaryDirectory() as tmp, Target(("127.0.0.1", 0), Tool) as upstream:
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        try:
            check(tmp, upstream)
        finally:
            upstream.shutdown()
    print("PASS ContextForge live dispatch and masking")
