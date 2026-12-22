"""Run a dedicated, authenticated model endpoint in front of an LLM gateway."""

import argparse
import asyncio
import hmac
import inspect
import json
import math
import os
from threading import BoundedSemaphore
from time import monotonic
from urllib.parse import urlsplit

from .agent import _audit_context, _load_json
from .ingress import _declared_over_limit, _reject
from .model import _ModelPolicy, _Rejected, _request_headers
from .output import inspect_completion
from .rules import load_agent_policy


_PATHS = {"chat": "/v1/chat/completions", "responses": "/v1/responses", "anthropic": "/v1/messages"}
_VERSION = b"2023-06-01"


async def _body(receive, limit):
    # Keep a single event as bytes. A bytearray bounds the allocation even if
    # the client delivers a large number of tiny (or empty) events.
    buffer = None
    while True:
        event = await receive()
        if event["type"] == "http.disconnect":
            return None
        if event["type"] != "http.request":
            raise _Rejected("Invalid request event")
        chunk = event.get("body", b"")
        if len(chunk) + (len(buffer) if buffer is not None else 0) > limit:
            raise _Rejected("DLP request body too large", 413)
        if buffer is None:
            if not event.get("more_body"):
                return chunk
            buffer = bytearray()
        buffer.extend(chunk)
        if not event.get("more_body"):
            return bytes(buffer)


def _decode(body):
    try:
        data = _load_json(body.decode("utf-8"))
    except (ValueError, RecursionError):
        raise _Rejected("Unsupported DLP input") from None
    if not isinstance(data, dict):
        raise _Rejected("Unsupported DLP input")
    return data


async def _hook(callback, hook_timeout, *args):
    try:
        result = callback(*args)
        if inspect.isawaitable(result):
            result = await asyncio.wait_for(result, hook_timeout)
        return result
    except asyncio.TimeoutError:
        raise _Rejected("Policy hook timeout", 504) from None
    except Exception:
        raise _Rejected("Policy hook failed", 500) from None


def _require_allow(allowed):
    if type(allowed) is not bool:
        raise _Rejected("Policy hook failed", 500)
    if not allowed:
        raise _Rejected("Request denied by policy", 403)


async def _verified(body, policy, limit, rewrite, allow_if, native_hook, hook_timeout):
    data = _decode(body)
    if rewrite is not None:
        replacement = await _hook(rewrite, hook_timeout, data)
        if not isinstance(replacement, dict):
            raise _Rejected("Policy hook failed", 500)
        try:
            body = json.dumps(replacement, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        except (TypeError, ValueError, RecursionError):
            raise _Rejected("Invalid rewritten input") from None
        if len(body) > limit:
            raise _Rejected("DLP request body too large", 413)
        # Validate the serialized snapshot. No subsequent mutation of either
        # dictionary (including one by allow_if) can change the forwarded bytes.
        data = _decode(body)
    if native_hook is not None:
        # Unchanged input stays byte-for-byte identical. An edited body must
        # pass the same size, JSON, model, schema and field checks as the input.
        edited = await _hook(native_hook.rewrite, hook_timeout, policy.protocol, body)
        if edited is not None:
            if type(edited) is not bytes:
                raise _Rejected("Policy hook failed", 500)
            if len(edited) > limit:
                raise _Rejected("DLP request body too large", 413)
            body = edited
            data = _decode(body)
    try:
        matched = policy.inspect(data)
    except (ValueError, RecursionError):
        raise _Rejected("Unsupported DLP input") from None
    if matched:
        raise _Rejected("Request matched DLP policy")
    streaming = data.get("stream", False)
    if native_hook is not None:
        _require_allow(await _hook(native_hook.allow, hook_timeout, policy.protocol, body))
    if allow_if is not None:
        _require_allow(await _hook(allow_if, hook_timeout, data))
    return body, streaming


def _endpoint(origin):
    if not isinstance(origin, str) or any(c in origin for c in "@?#%\\") or not origin.isascii():
        raise ValueError("expected a gateway origin")
    if any(ord(c) <= 32 or ord(c) == 127 for c in origin):
        raise ValueError("invalid gateway origin")
    parsed = urlsplit(origin)
    if not parsed.hostname or parsed.path not in ("", "/") or parsed.port == 0:
        raise ValueError("use the gateway origin without a path")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1", "localhost"}
    ):
        raise ValueError("use HTTPS outside loopback")
    return origin.rstrip("/")


def _valid_token(value):
    return isinstance(value, str) and value.isascii() and value.isprintable() and value and " " not in value


def create_gateway(policy, *, gateway, base_url, model, token, client_token,
                   max_body_bytes=4 * 1024 * 1024, max_in_flight=8, upload_timeout=30.0,
                   max_streams=None, stream_timeout=120.0, protocol="chat", rewrite=None, allow_if=None, native_hook=None, hook_timeout=5.0,
                   inspect_output=False, max_response_bytes=4 * 1024 * 1024, response_timeout=120.0,
                   quality_patterns=(), fallback_base_url=None, fallback_token=None, cooldown_seconds=30.0,
                   reload_seconds=None, meter=None):
    """Build an ASGI service for one protocol and model with fixed upstream credentials.

    Python rewrite(dict) precedes native_hook.rewrite(protocol, bytes).
    After schema and DLP checks, native_hook.allow(protocol, bytes) and
    allow_if(dict) may each veto the final snapshot. hook_timeout applies to
    each awaitable, never to blocking code or synchronous Rust execution.
    inspect_output holds Chat text until a complete privacy verdict. Only a
    quality pattern can authorize a second attempt at a configured origin.
    """
    import httpx
    from .operations import GatewayMetrics, PolicyFile

    from streamredact_native import Scanner

    if gateway not in ("bifrost", "litellm"):
        raise ValueError("expected bifrost or litellm")
    if not _valid_token(token) or not _valid_token(client_token) or token == client_token:
        raise ValueError("configure distinct nonempty gateway and client credentials")
    if type(upload_timeout) not in (int, float) or not math.isfinite(upload_timeout) or upload_timeout <= 0:
        raise ValueError("upload_timeout must be positive and finite")
    if protocol not in _PATHS:
        raise ValueError("expected chat, responses or anthropic")
    for name, value in (("max_body_bytes", max_body_bytes), ("max_in_flight", max_in_flight)):
        if type(value) is not int or value < 1:
            raise ValueError(f"{name} must be a positive integer")
    if type(hook_timeout) not in (int, float) or not math.isfinite(hook_timeout) or hook_timeout <= 0:
        raise ValueError("hook_timeout must be positive and finite")
    if any(fn is not None and not callable(fn) for fn in (rewrite, allow_if)):
        raise TypeError("expected callable hooks")
    if native_hook is not None and not all(callable(getattr(native_hook, name, None))
                                           for name in ("rewrite", "allow")):
        raise TypeError("native_hook must provide rewrite and allow methods")
    watch = None
    if reload_seconds is not None:
        if type(reload_seconds) not in (float, int) or not math.isfinite(reload_seconds) or reload_seconds < 0.1:
            raise ValueError("reload_seconds must be finite and at least 0.1")
        try:
            watch = PolicyFile(policy, model, protocol)
        except (OSError, TypeError, ValueError):
            raise ValueError("Expected a valid policy file for reload") from None
    guard = None if watch else _ModelPolicy(policy, model, protocol)
    metrics = GatewayMetrics(meter, protocol) if meter is not None else None
    path = _PATHS[protocol]
    anthropic = protocol == "anthropic"
    url = _endpoint(base_url) + ("/anthropic" if anthropic and gateway == "bifrost" else "") + path
    auth_name = b"x-api-key" if anthropic else b"authorization"
    client_auth = (b"" if anthropic else b"Bearer ") + client_token.encode("ascii")
    if type(inspect_output) is not bool or (inspect_output and protocol != "chat"):
        raise ValueError("output inspection requires Chat Completions")
    if type(max_response_bytes) is not int or max_response_bytes < 1:
        raise ValueError("max_response_bytes must be a positive integer")
    for name, value in (("response_timeout", response_timeout), ("cooldown_seconds", cooldown_seconds)):
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be positive and finite")
    if (not isinstance(quality_patterns, (list, tuple))
            or any(not isinstance(p, str) or not p for p in quality_patterns)
            or (quality_patterns and not inspect_output)):
        raise ValueError("quality patterns require output inspection and nonempty patterns")
    quality = Scanner(list(quality_patterns), []) if quality_patterns else None
    targets = [(url, token)]
    if fallback_base_url is not None or fallback_token is not None:
        if quality is None or not _valid_token(fallback_token) or fallback_token in (token, client_token):
            raise ValueError("configure quality rules and a separate fallback credential")
        alternate = _endpoint(fallback_base_url) + path
        if httpx.URL(alternate) == httpx.URL(url):
            raise ValueError("configure a distinct fallback origin")
        targets.append((alternate, fallback_token))
    cooling = {}

    def request_for(target, credential, body):
        auth = ({"x-bf-vk": credential} if gateway == "bifrost"
                else {"authorization": "Bearer " + credential})
        if anthropic:
            auth["anthropic-version"] = _VERSION.decode()
        # A transport has no cookie jar, redirect handling or environment proxy.
        return httpx.Request(
            "POST", target, content=body, headers={**auth, "content-type": "application/json",
                                                  "accept-encoding": "identity"},
            extensions={"timeout": httpx.Timeout(120, connect=5, pool=5).as_dict()},
        )

    async def attempt(request, send, streaming, snapshot):
        audit = _audit_context.get()
        if audit is not None:
            await audit["record"]("dispatch", "forward")
        try:
            response = await transport.handle_async_request(request)
        except httpx.TimeoutException:
            raise _Rejected("Gateway timeout", 504) from None
        except httpx.HTTPError:
            raise _Rejected("Gateway unavailable", 502) from None
        try:
            media = response.headers.get("content-type", "").partition(";")[0].strip().lower()
            if response.status_code != 200:
                status = response.status_code if 400 <= response.status_code < 500 else 502
                raise _Rejected("Gateway rejected the request", status)
            if (media not in ("application/json", "text/event-stream")
                    or response.headers.get("content-encoding", "identity").lower() != "identity"
                    or streaming != (media == "text/event-stream")):
                raise _Rejected("Unsupported gateway response", 502)
            if inspect_output:
                return await inspect_completion(response, policy=snapshot.policy, model=model, streaming=streaming,
                                                limit=max_response_bytes, quality=quality)
            await start(send, media)
            async for chunk in response.aiter_raw():
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b""})
        finally:
            await response.aclose()

    async def start(send, media):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", media.encode()), (b"cache-control", b"no-store")]})

    if max_streams is None:
        max_streams = max(1, max_in_flight - 1)
    if type(max_streams) is not int or not 1 <= max_streams <= max_in_flight:
        raise ValueError("max_streams must be between 1 and max_in_flight")
    if type(stream_timeout) not in (int, float) or not math.isfinite(stream_timeout) or stream_timeout <= 0:
        raise ValueError("stream_timeout must be positive and finite")
    streams = BoundedSemaphore(max_streams)

    async def forward(body, send):
        # Pin the same snapshot across awaits, inspected replies and quality retries.
        snapshot = watch.current if watch else guard
        started_at = monotonic() if metrics else None
        outcome = "error"
        try:
            body, streaming = await _verified(body, snapshot, max_body_bytes, rewrite, allow_if, native_hook, hook_timeout)
            outcome = "allow"
        except _Rejected:
            outcome = "deny"
            raise
        finally:
            if metrics:
                metrics.decision(outcome, monotonic() - started_at)
        if not streaming:
            return await dispatch(body, send, streaming, snapshot)
        if not streams.acquire(blocking=False):
            raise _Rejected("Stream capacity reached", 429)
        try:
            started = False

            async def tracked(event):
                nonlocal started
                if event["type"] == "http.response.start":
                    started = True
                await send(event)

            try:
                return await asyncio.wait_for(dispatch(body, tracked, streaming, snapshot), stream_timeout)
            except asyncio.TimeoutError:
                if started:
                    # The HTTP status is committed. Abort instead of sending a second response.
                    raise
                raise _Rejected("Stream deadline exceeded", 504) from None
        finally:
            streams.release()

    async def dispatch(body, send, streaming, snapshot):
        attempted = False
        for target, credential in targets:
            if target in cooling and cooling[target] > monotonic():
                continue
            attempted = True
            request = request_for(target, credential, body)
            if not inspect_output:
                return await attempt(request, send, streaming, snapshot)
            try:
                result = await asyncio.wait_for(attempt(request, send, streaming, snapshot), response_timeout)
            except (asyncio.TimeoutError, httpx.TimeoutException):
                raise _Rejected("Gateway timeout", 504) from None
            except httpx.HTTPError:
                raise _Rejected("Gateway unavailable", 502) from None
            if result is not None:
                await start(send, "text/event-stream" if streaming else "application/json")
                return await send({"type": "http.response.body", "body": result})
            if len(targets) > 1:
                cooling[target] = monotonic() + cooldown_seconds
        if attempted:
            raise _Rejected("Response failed quality policy", 502)
        raise _Rejected("No eligible gateway", 503)

    async def process(body, receive, send):
        sending = asyncio.create_task(forward(body, send))
        disconnected = asyncio.create_task(receive())
        try:
            done, _ = await asyncio.wait((sending, disconnected), return_when=asyncio.FIRST_COMPLETED)
            if sending in done:
                await sending
        finally:
            for task in (sending, disconnected):
                task.cancel()
            await asyncio.gather(sending, disconnected, return_exceptions=True)

    slots = BoundedSemaphore(max_in_flight)
    transport = httpx.AsyncHTTPTransport(trust_env=False, limits=httpx.Limits(max_connections=max_in_flight))

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            await receive()
            watcher = asyncio.create_task(watch.watch(reload_seconds, metrics)) if watch else None
            try:
                await send({"type": "lifespan.startup.complete"})
                await receive()
            finally:
                if watcher:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
                await transport.aclose()
            return await send({"type": "lifespan.shutdown.complete"})
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        credentials = [v for k, v in scope.get("headers", ()) if k.lower() == auth_name]
        if len(credentials) != 1 or not hmac.compare_digest(credentials[0], client_auth):
            return await _reject(send, "Authentication required", 401)
        if not slots.acquire(blocking=False):
            return await _reject(send, "Gateway capacity reached", 429)
        try:
            headers = _request_headers(scope, path)
            if anthropic:
                versions = [v for k, v in scope["headers"] if k.lower() == b"anthropic-version"]
                if versions != [_VERSION]:
                    raise _Rejected("Unsupported Anthropic version")
            if any(k == b"content-encoding" and v.strip().lower() != b"identity" for k, v in headers):
                raise _Rejected("Unsupported DLP content encoding", 415)
            if _declared_over_limit(headers, max_body_bytes):
                raise _Rejected("DLP request body too large", 413)
            try:
                body = await asyncio.wait_for(_body(receive, max_body_bytes), upload_timeout)
            except asyncio.TimeoutError:
                raise _Rejected("Upload timeout", 408) from None
            if body is not None:
                await process(body, receive, send)
        except _Rejected as error:
            await _reject(send, *error.args)
        finally:
            slots.release()

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway", choices=("litellm", "bifrost"), required=True)
    parser.add_argument("--protocol", choices=tuple(_PATHS), default="chat")
    parser.add_argument("--base-url", required=True, help="Upstream origin without /v1")
    parser.add_argument("--model", required=True)
    parser.add_argument("--policy", required=True, help="Path to a local JSON rule file")
    parser.add_argument("--reviewer-keys", help="Require Ed25519 approval using a trusted reviewer map")
    parser.add_argument("--audit-file", help="Append and sync approval events to a local JSONL file")
    parser.add_argument("--approval", help="Require reviewed policy bundle, route and UTC expiry")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8787, type=int)
    parser.add_argument("--max-body-bytes", default=4 * 1024 * 1024, type=int)
    parser.add_argument("--upload-timeout", type=float, default=30.0, help="Upload deadline in seconds")
    parser.add_argument("--max-streams", type=int, help="Max concurrent streams (default max-in-flight minus one, minimum one)")
    parser.add_argument("--stream-timeout", type=float, default=120.0, help="Absolute stream deadline in seconds (default 120)")
    parser.add_argument("--max-in-flight", default=8, type=int)
    parser.add_argument("--inspect-output", action="store_true", help="Hold Chat text until inspected")
    parser.add_argument("--max-response-bytes", type=int, default=4 * 1024 * 1024)
    parser.add_argument("--response-timeout", type=float, default=120.0)
    parser.add_argument("--quality-pattern", dest="quality_patterns", action="append", default=[])
    parser.add_argument("--fallback-base-url", help="Approved second gateway origin for quality misses")
    parser.add_argument("--cooldown-seconds", type=float, default=30.0)
    parser.add_argument("--reload-seconds", type=float, help="Poll an unsigned policy file (minimum 0.1 s)")
    parser.add_argument("--otlp-metrics-endpoint", help="OTLP/HTTP metrics URL including /v1/metrics")
    args = vars(parser.parse_args())
    endpoint = args.pop("otlp_metrics_endpoint")
    from contextlib import ExitStack
    if args["fallback_base_url"] is not None:
        args["fallback_token"] = os.getenv("STREAMREDACT_FALLBACK_TOKEN")
    with ExitStack() as resources:
        try:
            import uvicorn

            host, port = args.pop("host"), args.pop("port")
            from .approval import load_approved, audit_app
            path = args.pop("policy")
            approval = args.pop("approval")
            keys = args.pop("reviewer_keys")
            audit_file = args.pop("audit_file")
            if approval is None and (keys is not None or audit_file is not None):
                parser.error("--reviewer-keys and --audit-file require --approval")
            if approval is not None:
                if args["reload_seconds"] is not None:
                    parser.error("signed approvals cannot be hot reloaded")
                if keys is None:
                    parser.error("--approval requires --reviewer-keys")
                policy, spec = load_approved(path, approval, args["protocol"], keys)
            else:
                policy = path if args["reload_seconds"] is not None else load_agent_policy(path)
            if endpoint is not None:
                from .operations import otlp_provider
                try:
                    provider = otlp_provider(endpoint)
                except ImportError:
                    parser.error("OTLP unavailable. Install streamredact[gateway,telemetry] in a dedicated environment without xds-protos")
                resources.callback(provider.shutdown)
                args["meter"] = provider.get_meter("streamredact.gateway")
            app = create_gateway(policy, token=os.getenv("STREAMREDACT_UPSTREAM_TOKEN"),
                                 client_token=os.getenv("STREAMREDACT_CLIENT_TOKEN"), **args)
        except ImportError:
            parser.error("install streamredact with the gateway extra")
        except ValueError as exc:
            parser.error(str(exc))
        if approval is not None:
            try:
                app = audit_app(app, spec, args["protocol"], audit_file=audit_file, signed=keys is not None)
            except (OSError, ValueError):
                parser.error("failed to open approval audit file")
        uvicorn.run(app, host=host, port=port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
