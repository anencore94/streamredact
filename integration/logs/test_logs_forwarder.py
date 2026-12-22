"""Tests for the loopback OTLP/HTTP JSON and Fluent Bit HTTP JSON forwarder."""
import http.client
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forwarder  # noqa: E402
from streamredact import Scanner  # noqa: E402

PATTERN = r"DEMO-[0-9]{6}\b"
REDACTED = "[REDACTED]"


class RecordingHandler(BaseHTTPRequestHandler):
    def log_message(self, _format, *_args):
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        self.server.requests.append(
            {
                "path": self.path,
                "content_type": self.headers.get("Content-Type"),
                "body": body,
            }
        )
        payload = b"upstream body DEMO-123456"
        self.send_response(self.server.response_status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class RecordingServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler):
        super().__init__(address, handler)
        self.requests = []
        self.response_status = 200


def start_server(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


def request(port, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read()
        return response.status, dict(response.getheaders()), data
    finally:
        connection.close()


def otlp_payload():
    return {
        "resourceLogs": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "checkout"}},
                        {
                            "key": "account",
                            "value": {"stringValue": "ticket DEMO-123456"},
                        },
                    ]
                },
                "scopeLogs": [
                    {
                        "scope": {
                            "name": "demo",
                            "attributes": [
                                {
                                    "key": "scope.secret",
                                    "value": {"stringValue": "DEMO-123456"},
                                }
                            ],
                        },
                        "logRecords": [
                            {
                                "timeUnixNano": "1700000000000000000",
                                "severityText": "INFO",
                                "body": {
                                    "stringValue": "ticket DEMO-123456 closed near DEMO-1234567"
                                },
                                "attributes": [
                                    {
                                        "key": "message",
                                        "value": {"stringValue": "nested DEMO-123456"},
                                    },
                                    {
                                        "key": "count",
                                        "value": {"intValue": "2"},
                                    },
                                    {
                                        "key": "list",
                                        "value": {
                                            "arrayValue": {
                                                "values": [
                                                    {"stringValue": "array DEMO-123456"}
                                                ]
                                            }
                                        },
                                    },
                                    {
                                        "key": "kv",
                                        "value": {
                                            "kvlistValue": {
                                                "values": [
                                                    {
                                                        "key": "inner",
                                                        "value": {
                                                            "stringValue": "kv DEMO-123456"
                                                        },
                                                    }
                                                ]
                                            }
                                        },
                                    },
                                ],
                            }
                        ],
                    }
                ],
            }
        ]
    }


class ForwarderTests(unittest.TestCase):
    def setUp(self):
        self.upstream = RecordingServer(("127.0.0.1", 0), RecordingHandler)
        start_server(self.upstream)
        self.addCleanup(self._stop, self.upstream)
        self.scanner = Scanner([PATTERN], [])
        self.forwarder = self._make_forwarder(
            otlp_upstream=self._upstream_url("/v1/logs"),
            fluent_upstream=self._upstream_url("/v1/fluent"),
        )

    def test_ipv6_loopback(self):
        host, _ = forwarder.parse_listen("[::1]:4319")
        if not forwarder.socket.has_ipv6:
            self.skipTest("IPv6 unavailable")
        with forwarder.LogsForwarderServer((host, 0), self.scanner, None, None) as server:
            self.assertEqual(server.server_address[0], "::1")

    def _upstream_url(self, path):
        return f"http://127.0.0.1:{self.upstream.server_address[1]}{path}"

    def _make_forwarder(
        self, otlp_upstream=None, fluent_upstream=None, max_body_bytes=forwarder.MAX_BODY_BYTES
    ):
        otlp = (
            forwarder.parse_loopback_upstream(otlp_upstream)
            if otlp_upstream is not None
            else None
        )
        fluent = (
            forwarder.parse_loopback_upstream(fluent_upstream)
            if fluent_upstream is not None
            else None
        )
        server = forwarder.LogsForwarderServer(
            ("127.0.0.1", 0),
            self.scanner,
            otlp,
            fluent,
            max_body_bytes=max_body_bytes,
        )
        start_server(server)
        self.addCleanup(self._stop, server)
        return server

    def _stop(self, server):
        server.shutdown()
        server.server_close()

    @property
    def port(self):
        return self.forwarder.server_address[1]

    def _post(self, path, body, content_type="application/json", headers=None):
        all_headers = {"Content-Type": content_type}
        if headers:
            all_headers.update(headers)
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
        return request(self.port, "POST", path, body=body, headers=all_headers)

    def test_otlp_json_redacts_all_string_values_and_forwards_once(self):
        status, _headers, data = self._post("/v1/logs", otlp_payload())
        self.assertEqual(status, 200, data)
        self.assertEqual(json.loads(data), {})
        self.assertEqual(len(self.upstream.requests), 1)
        sent = self.upstream.requests[0]
        self.assertEqual(sent["path"], "/v1/logs")
        self.assertEqual(sent["content_type"], "application/json")
        forwarded = json.loads(sent["body"])
        resource_log = forwarded["resourceLogs"][0]
        resource_attrs = {
            item["key"]: item["value"] for item in resource_log["resource"]["attributes"]
        }
        self.assertEqual(
            resource_attrs["service.name"], {"stringValue": "checkout"}
        )
        self.assertEqual(
            resource_attrs["account"], {"stringValue": "ticket [REDACTED]"}
        )
        scope_log = resource_log["scopeLogs"][0]
        self.assertEqual(
            scope_log["scope"]["attributes"][0]["value"],
            {"stringValue": "[REDACTED]"},
        )
        record = scope_log["logRecords"][0]
        self.assertEqual(record["severityText"], "INFO")
        self.assertEqual(
            record["body"]["stringValue"],
            "ticket [REDACTED] closed near DEMO-1234567",
        )
        attrs = {item["key"]: item["value"] for item in record["attributes"]}
        self.assertEqual(attrs["message"], {"stringValue": "nested [REDACTED]"})
        self.assertEqual(attrs["count"], {"intValue": "2"})
        self.assertEqual(
            attrs["list"],
            {"arrayValue": {"values": [{"stringValue": "array [REDACTED]"}]}},
        )
        self.assertEqual(
            attrs["kv"],
            {
                "kvlistValue": {
                    "values": [
                        {"key": "inner", "value": {"stringValue": "kv [REDACTED]"}}
                    ]
                }
            },
        )
        self.assertEqual(sent["body"].count(b"[REDACTED]"), 6)
        self.assertNotIn(b"ticket DEMO-123456", sent["body"])

    def test_fluent_json_redacts_nested_strings_and_preserves_shape(self):
        payload = [
            {
                "date": 1700000000.5,
                "level": "info",
                "message": "ticket DEMO-123456 closed near DEMO-1234567",
                "nested": {
                    "secret": "DEMO-123456",
                    "count": 3,
                    "items": ["DEMO-123456", True, None],
                },
            },
            {"date": "2026-01-01T00:00:00Z", "tag": "demo", "message": "clean"},
        ]
        status, _headers, data = self._post("/v1/fluent", payload)
        self.assertEqual(status, 200, data)
        self.assertEqual(len(self.upstream.requests), 1)
        sent = self.upstream.requests[0]
        self.assertEqual(sent["path"], "/v1/fluent")
        self.assertEqual(sent["content_type"], "application/json")
        forwarded = json.loads(sent["body"])
        self.assertIsInstance(forwarded, list)
        self.assertEqual(
            forwarded[0],
            {
                "date": 1700000000.5,
                "level": "info",
                "message": "ticket [REDACTED] closed near DEMO-1234567",
                "nested": {
                    "secret": "[REDACTED]",
                    "count": 3,
                    "items": ["[REDACTED]", True, None],
                },
            },
        )
        self.assertEqual(forwarded[1], payload[1])
        self.assertEqual(sent["body"].count(b"[REDACTED]"), 3)
        self.assertNotIn(b"ticket DEMO-123456", sent["body"])

    def test_fluent_single_object_is_forwarded_without_unredacted_text(self):
        status, _headers, _data = self._post(
            "/v1/fluent", {"message": "single DEMO-123456"}
        )
        self.assertEqual(status, 200)
        forwarded = json.loads(self.upstream.requests[0]["body"])
        self.assertEqual(forwarded, {"message": "single [REDACTED]"})

    def test_rejects_unsupported_channels_content_types_and_methods(self):
        cases = [
            ("POST", "/v1/logs", b"\x08\x01", "application/x-protobuf", 415),
            ("POST", "/v1/logs", b"\x08\x01", "application/msgpack", 415),
            ("POST", "/v1/fluent", b"\x81\xa1a", "application/x-msgpack", 415),
            ("POST", "/v1/fluent", b"{}", "application/gelf", 415),
            ("POST", "/v1/logs", b"{}", "text/plain", 415),
            ("POST", "/v1/logs", b"{}", "application/json; charset=latin-1", 415),
            (
                "POST",
                "/v1/logs",
                b"{}",
                "application/json",
                415,
                {"Content-Encoding": "gzip"},
            ),
            ("POST", "/v1/logs", b"{}", "application/json", 400, {"Transfer-Encoding": "chunked"}),
            ("POST", "/v1/traces", b"{}", "application/json", 404),
            ("GET", "/v1/logs", None, None, 405),
            ("PUT", "/v1/fluent", b"{}", "application/json", 405),
        ]
        for case in cases:
            method, path, body, content_type, expected = case[:5]
            extra = case[5] if len(case) > 5 else None
            with self.subTest(method=method, path=path, content_type=content_type, extra=extra):
                headers = dict(extra or {})
                if content_type is not None:
                    headers["Content-Type"] = content_type
                status, _headers, data = request(
                    self.port, method, path, body=body, headers=headers
                )
                self.assertEqual(status, expected, data)
        self.assertEqual(self.upstream.requests, [])

    def test_rejects_invalid_otlp_payloads_without_forwarding(self):
        key_match = otlp_payload()
        key_match["resourceLogs"][0]["resource"]["attributes"][0]["key"] = "DEMO-123456"
        invalid = [
            b'{"resourceLogs":[',
            b'{"resourceLogs":[],"resourceLogs":[]}',
            b'{"resourceSpans":[]}',
            b'{"resourceMetrics":[]}',
            b'{"resourceLogs":[{"scopeLogs":[{"logRecords":[1]}]}]}',
            b'{"resourceLogs":[{"scopeLogs":"bad"}]}',
            b'{"resourceLogs":[{"scopeLogs":[{"logRecords":[{"body":{"bytesValue":"REVNT"}}]}]}]}',
            b'{"resourceLogs":[{"scopeLogs":[{"logRecords":[{"body":{"stringValue":"bad\\ud800"}}]}]}]}',
            json.dumps(key_match).encode(),
        ]
        for body in invalid:
            with self.subTest(body=body[:80]):
                status, _headers, _data = self._post("/v1/logs", body)
                self.assertEqual(status, 400)
        self.assertEqual(self.upstream.requests, [])

    def test_rejects_invalid_fluent_payloads_without_forwarding(self):
        key_match = [{"DEMO-123456": "value"}]
        too_many = [{} for _ in range(forwarder.MAX_RECORDS + 1)]
        invalid = [
            b'[{"message":"x"',
            b'[{"message":"x"},]',
            b'{"message":"x","message":"y"}',
            b'[]',
            b'"text"',
            b'[1]',
            b'[{"message":NaN}]',
            json.dumps(key_match).encode(),
            json.dumps(too_many).encode(),
        ]
        for body in invalid:
            with self.subTest(body=body[:80]):
                status, _headers, _data = self._post("/v1/fluent", body)
                self.assertIn(status, (400, 413))
        self.assertEqual(self.upstream.requests, [])

    def test_configured_output_limit(self):
        bounded = self._make_forwarder(fluent_upstream=self._upstream_url("/v1/fluent"),
                                       max_body_bytes=25)
        bounded.replacement = b"x" * 64
        status, _, _ = request(bounded.server_port, "POST", "/v1/fluent",
                               body=b'{"x":"DEMO-123456"}', headers={"Content-Type": "application/json"})
        self.assertEqual(status, 413)
        self.assertEqual(self.upstream.requests, [])

    def test_body_limit_is_enforced_before_forwarding(self):
        bounded = self._make_forwarder(
            otlp_upstream=self._upstream_url("/v1/logs"),
            fluent_upstream=self._upstream_url("/v1/fluent"),
            max_body_bytes=256,
        )
        exact = b'{"resourceLogs":[]}' + b" " * (256 - len(b'{"resourceLogs":[]}'))
        status, _headers, data = request(
            bounded.server_address[1],
            "POST",
            "/v1/logs",
            body=exact,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200, data)
        self.assertEqual(len(self.upstream.requests), 1)
        oversized = exact + b" "
        status, _headers, data = request(
            bounded.server_address[1],
            "POST",
            "/v1/logs",
            body=oversized,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 413, data)
        self.assertEqual(len(self.upstream.requests), 1)

    def test_upstream_failure_returns_generic_error_without_retry(self):
        self.upstream.response_status = 500
        status, _headers, data = self._post("/v1/logs", otlp_payload())
        self.assertEqual(status, 502)
        self.assertNotIn(b"DEMO-123456", data)
        self.assertNotIn(b"upstream body", data)
        self.assertEqual(len(self.upstream.requests), 1)

    def test_missing_upstream_returns_503_without_dispatch(self):
        server = self._make_forwarder(otlp_upstream=None, fluent_upstream=None)
        status, _headers, data = request(
            server.server_address[1],
            "POST",
            "/v1/logs",
            body=json.dumps(otlp_payload()).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 503, data)
        self.assertEqual(self.upstream.requests, [])

    def test_channels_use_their_own_upstreams(self):
        otlp_upstream = RecordingServer(("127.0.0.1", 0), RecordingHandler)
        fluent_upstream = RecordingServer(("127.0.0.1", 0), RecordingHandler)
        start_server(otlp_upstream)
        start_server(fluent_upstream)
        self.addCleanup(self._stop, otlp_upstream)
        self.addCleanup(self._stop, fluent_upstream)
        server = self._make_forwarder(
            otlp_upstream=f"http://127.0.0.1:{otlp_upstream.server_address[1]}/v1/logs",
            fluent_upstream=f"http://127.0.0.1:{fluent_upstream.server_address[1]}/v1/fluent",
        )
        status, _headers, _data = request(
            server.server_address[1],
            "POST",
            "/v1/logs",
            body=json.dumps(otlp_payload()).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        status, _headers, _data = request(
            server.server_address[1],
            "POST",
            "/v1/fluent",
            body=json.dumps([{"message": "DEMO-123456"}]).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(otlp_upstream.requests), 1)
        self.assertEqual(len(fluent_upstream.requests), 1)
        self.assertEqual(otlp_upstream.requests[0]["path"], "/v1/logs")
        self.assertEqual(fluent_upstream.requests[0]["path"], "/v1/fluent")
        self.assertIn(b"DEMO-1234567", otlp_upstream.requests[0]["body"])
        self.assertNotRegex(otlp_upstream.requests[0]["body"], rb"DEMO-123456\b")
        self.assertNotIn(b"DEMO-123456", fluent_upstream.requests[0]["body"])

    def test_loopback_upstream_validation(self):
        for url in [
            "http://example.com/v1/logs",
            "ftp://127.0.0.1/v1/logs",
            "http://user:pass@127.0.0.1/v1/logs",
            "http://127.0.0.1:0/v1/logs",
        ]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                forwarder.parse_loopback_upstream(url)
        self.assertEqual(
            forwarder.parse_loopback_upstream("http://127.0.0.1:4319/v1/logs"),
            ("http", "127.0.0.1", 4319, "/v1/logs"),
        )


if __name__ == "__main__":
    unittest.main()
