#!/usr/bin/env python3
"""Loopback redacting forwarder for OTLP/HTTP JSON logs and Fluent Bit HTTP JSON.

The process accepts one bounded request, validates the supported protocol and
redacts every string value with an installed StreamRedact Scanner before making
one POST to a loopback upstream. Unsupported channels and malformed payloads are
rejected before any upstream connection is opened. There is no raw fallback,
redirect following or retry.
"""
from __future__ import annotations

import argparse
import http.client
import json
import math
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from streamredact import Scanner

MAX_BODY_BYTES = 1024 * 1024
MAX_RECORDS = 4096
MAX_DEPTH = 32
DEFAULT_PATTERN = r"DEMO-[0-9]{6}\b"
DEFAULT_REPLACEMENT = b"[REDACTED]"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
UPSTREAM_TIMEOUT = 5.0
MAX_UPSTREAM_RESPONSE = 64 * 1024


class RequestError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("non-finite JSON number")


def parse_json(body: bytes, max_bytes: int):
    if len(body) > max_bytes:
        raise RequestError(413, "request body exceeds limit")
    try:
        text = body.decode("utf-8")
        return json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise RequestError(400, "invalid UTF-8 JSON") from None


def _encode_text(text: str) -> bytes:
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        raise RequestError(400, "invalid Unicode string") from None


def redact_text(scanner: Scanner, text: str, replacement: bytes) -> str:
    raw = _encode_text(text)
    field = scanner.redactor(replacement=replacement)
    clean = field.push(raw) + field.finish()
    try:
        return clean.decode("utf-8")
    except UnicodeDecodeError:
        raise RequestError(400, "invalid redaction replacement") from None


def key_matches(scanner: Scanner, key: str) -> bool:
    return scanner.scan_chunks([_encode_text(key)]) is not None


def redact_value(scanner: Scanner, node, replacement: bytes, depth: int = 0):
    if depth > MAX_DEPTH:
        raise RequestError(400, "JSON nesting exceeds limit")
    if isinstance(node, str):
        return redact_text(scanner, node, replacement)
    if node is None or isinstance(node, bool):
        return node
    if isinstance(node, int):
        return node
    if isinstance(node, float):
        if not math.isfinite(node):
            raise RequestError(400, "non-finite JSON number")
        return node
    if isinstance(node, list):
        return [redact_value(scanner, item, replacement, depth + 1) for item in node]
    if isinstance(node, dict):
        clean = {}
        for key, value in node.items():
            if not isinstance(key, str) or key_matches(scanner, key):
                raise RequestError(400, "policy match in field name")
            clean[key] = redact_value(scanner, value, replacement, depth + 1)
        return clean
    raise RequestError(400, "unsupported JSON value")


def encode_json(doc) -> bytes:
    return json.dumps(
        doc,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _validate_otlp(doc, scanner) -> None:
    if not isinstance(doc, dict) or set(doc) != {"resourceLogs"}:
        raise RequestError(400, "expected OTLP/HTTP JSON logs payload")
    resource_logs = doc["resourceLogs"]
    if not isinstance(resource_logs, list):
        raise RequestError(400, "resourceLogs must be a list")

    records = 0

    def walk(node, depth: int) -> None:
        nonlocal records
        if depth > MAX_DEPTH:
            raise RequestError(400, "JSON nesting exceeds limit")
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "key" and (not isinstance(value, str) or key_matches(scanner, value)):
                    raise RequestError(400, "invalid or sensitive OTLP key")
                if key == "bytesValue":
                    # Base64 bytes are not inspected as text; reject instead of
                    # forwarding them unredacted.
                    raise RequestError(400, "unsupported OTLP bytesValue")
                if key == "logRecords":
                    if not isinstance(value, list):
                        raise RequestError(400, "logRecords must be a list")
                    records += len(value)
                    if records > MAX_RECORDS:
                        raise RequestError(413, "too many log records")
                    if any(not isinstance(item, dict) for item in value):
                        raise RequestError(400, "logRecords entries must be objects")
                walk(value, depth + 1)
        elif isinstance(node, list):
            for item in node:
                walk(item, depth + 1)

    walk(resource_logs, 1)
    for resource_log in resource_logs:
        if not isinstance(resource_log, dict):
            raise RequestError(400, "resourceLogs entries must be objects")
        scope_logs = resource_log.get("scopeLogs", [])
        if not isinstance(scope_logs, list):
            raise RequestError(400, "scopeLogs must be a list")
        for scope_log in scope_logs:
            if not isinstance(scope_log, dict):
                raise RequestError(400, "scopeLogs entries must be objects")
            if "logRecords" in scope_log and not isinstance(scope_log["logRecords"], list):
                raise RequestError(400, "logRecords must be a list")


def redact_otlp_json(
    body: bytes,
    scanner: Scanner,
    replacement: bytes = DEFAULT_REPLACEMENT,
    max_bytes: int = MAX_BODY_BYTES,
) -> bytes:
    doc = parse_json(body, max_bytes)
    _validate_otlp(doc, scanner)
    return encode_json(redact_value(scanner, doc, replacement))


def redact_fluent_json(
    body: bytes,
    scanner: Scanner,
    replacement: bytes = DEFAULT_REPLACEMENT,
    max_bytes: int = MAX_BODY_BYTES,
) -> bytes:
    doc = parse_json(body, max_bytes)
    if isinstance(doc, list):
        records = doc
    elif isinstance(doc, dict):
        # Preserve the exact top-level shape Fluent Bit sent (normally an array
        # for Format json; a single object is also a valid JSON record batch).
        records = [doc]
    else:
        raise RequestError(400, "expected Fluent Bit JSON record array")
    if not records:
        raise RequestError(400, "empty Fluent Bit record array")
    if len(records) > MAX_RECORDS:
        raise RequestError(413, "too many log records")
    if any(not isinstance(record, dict) for record in records):
        raise RequestError(400, "Fluent Bit records must be JSON objects")
    return encode_json(redact_value(scanner, doc, replacement))


def parse_loopback_upstream(url: str):
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError("invalid upstream URL") from None
    if parts.scheme not in ("http", "https"):
        raise ValueError("upstream must use http or https")
    host = (parts.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise ValueError("upstream host must be loopback")
    if parts.username is not None or parts.password is not None:
        raise ValueError("upstream URL must not include credentials")
    if parts.fragment:
        raise ValueError("upstream URL must not include a fragment")
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    if not 0 < port < 65536:
        raise ValueError("invalid upstream port")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return parts.scheme, host, port, path


def forward_upstream(upstream, body: bytes) -> None:
    if upstream is None:
        raise RequestError(503, "upstream is not configured")
    scheme, host, port, path = upstream
    connection_class = (
        http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    )
    connection = connection_class(host, port, timeout=UPSTREAM_TIMEOUT)
    try:
        connection.request(
            "POST",
            path,
            body=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
            },
        )
        response = connection.getresponse()
        response.read(MAX_UPSTREAM_RESPONSE)
        if not 200 <= response.status < 300:
            raise RequestError(502, "upstream rejected request")
    except RequestError:
        raise
    except (OSError, http.client.HTTPException):
        raise RequestError(502, "upstream unavailable") from None
    finally:
        connection.close()


class ForwarderHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 10

    def log_message(self, _format, *_args):
        # Do not log request details or payloads.
        return

    def _respond(self, status: int, payload, allow: str | None = None) -> None:
        self.close_connection = True
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            if allow:
                self.send_header("Allow", allow)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
        except OSError:
            pass

    def _read_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding") is not None:
            raise RequestError(400, "transfer encoding is not supported")
        for name in ("Content-Length", "Content-Type", "Content-Encoding"):
            if len(self.headers.get_all(name, [])) > 1:
                raise RequestError(400, "ambiguous headers")
        content_encoding = self.headers.get("Content-Encoding")
        if content_encoding is not None and content_encoding.strip().lower() != "identity":
            raise RequestError(415, "content encoding is not supported")

        content_type = self.headers.get("Content-Type", "")
        parts = [part.strip() for part in content_type.split(";")]
        media_type = parts[0].lower() if parts else ""
        if media_type != "application/json":
            raise RequestError(415, "only application/json is supported")
        for parameter in parts[1:]:
            if not parameter:
                continue
            if parameter.lower().startswith("charset="):
                charset = parameter.split("=", 1)[1].strip().strip('"').lower()
                if charset not in ("utf-8", "utf8"):
                    raise RequestError(415, "only UTF-8 JSON is supported")
            else:
                raise RequestError(415, "unsupported content type parameter")

        length_header = self.headers.get("Content-Length")
        if length_header is None:
            raise RequestError(411, "Content-Length is required")
        if not length_header.isascii() or not length_header.isdecimal():
            raise RequestError(400, "invalid Content-Length")
        try:
            length = int(length_header, 10)
        except ValueError:
            raise RequestError(400, "invalid Content-Length") from None
        if length < 0:
            raise RequestError(400, "invalid Content-Length")
        if length > self.server.max_body_bytes:
            raise RequestError(413, "request body exceeds limit")
        body = self.rfile.read(length)
        if len(body) != length:
            raise RequestError(400, "incomplete request body")
        return body

    def do_POST(self):
        try:
            if self.path == "/v1/logs":
                upstream = self.server.otlp_upstream
                redact = redact_otlp_json
                success = {}
            elif self.path == "/v1/fluent":
                upstream = self.server.fluent_upstream
                redact = redact_fluent_json
                success = {"status": "ok"}
            else:
                raise RequestError(404, "not found")
            body = self._read_body()
            clean = redact(
                body,
                self.server.scanner,
                self.server.replacement,
                self.server.max_body_bytes,
            )
            if len(clean) > self.server.max_body_bytes * 2:
                raise RequestError(413, "redacted output exceeds limit")
            forward_upstream(upstream, clean)
            self._respond(200, success)
        except RequestError as exc:
            self._respond(exc.status, {"error": exc.message})
        except Exception:
            self._respond(500, {"error": "internal error"})

    def _method_not_allowed(self):
        self._respond(405, {"error": "method not allowed"}, allow="POST")

    do_GET = _method_not_allowed
    do_HEAD = _method_not_allowed
    do_PUT = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_OPTIONS = _method_not_allowed


class LogsForwarderServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address,
        scanner: Scanner,
        otlp_upstream,
        fluent_upstream,
        replacement: bytes = DEFAULT_REPLACEMENT,
        max_body_bytes: int = MAX_BODY_BYTES,
    ):
        if address[0] not in LOOPBACK_HOSTS:
            raise ValueError("expected a loopback listener")
        if not isinstance(replacement, bytes) or len(replacement) > 64:
            raise ValueError("replacement must be at most 64 bytes")
        if scanner is None:
            raise ValueError("scanner is required")
        if max_body_bytes <= 0:
            raise ValueError("max_body_bytes must be positive")
        if address[0] == "::1":
            self.address_family = socket.AF_INET6
        self.scanner = scanner
        self.otlp_upstream = otlp_upstream
        self.fluent_upstream = fluent_upstream
        self.replacement = replacement
        self.max_body_bytes = max_body_bytes
        super().__init__(address, ForwarderHandler)


def parse_listen(value: str):
    host, separator, port_text = value.rpartition(":")
    if not separator:
        raise ValueError("listen address must be HOST:PORT")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    host = host.lower()
    if host not in LOOPBACK_HOSTS:
        raise ValueError("listen host must be loopback")
    try:
        port = int(port_text, 10)
    except ValueError:
        raise ValueError("invalid listen port") from None
    if not 0 < port < 65536:
        raise ValueError("invalid listen port")
    return host, port


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", default="127.0.0.1:4319", help="loopback HOST:PORT")
    parser.add_argument("--otlp-upstream", help="loopback upstream URL for POST /v1/logs")
    parser.add_argument("--fluent-upstream", help="loopback upstream URL for POST /v1/fluent")
    parser.add_argument(
        "--pattern",
        action="append",
        default=None,
        help="StreamRedact regex; repeat for multiple rules",
    )
    parser.add_argument(
        "--replacement",
        default="[REDACTED]",
        help="UTF-8 replacement bytes for matched string values",
    )
    args = parser.parse_args(argv)

    try:
        listen = parse_listen(args.listen)
        otlp_upstream = (
            parse_loopback_upstream(args.otlp_upstream)
            if args.otlp_upstream is not None
            else None
        )
        fluent_upstream = (
            parse_loopback_upstream(args.fluent_upstream)
            if args.fluent_upstream is not None
            else None
        )
        patterns = args.pattern if args.pattern else [DEFAULT_PATTERN]
        scanner = Scanner(patterns, [])
        replacement = args.replacement.encode("utf-8")
        replacement.decode("utf-8")
    except (ValueError, UnicodeError) as exc:
        parser.error(str(exc))
        return 2

    server = LogsForwarderServer(
        listen,
        scanner,
        otlp_upstream,
        fluent_upstream,
        replacement=replacement,
    )
    host, port = server.server_address[:2]
    if ":" in host:
        host = f"[{host}]"
    print(f"streamredact logs forwarder listening on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
