# Guard tool calls at an MCP gateway

Available since 0.3.0. Use the ContextForge plugin when the gateway already decoded
tool arguments. Use the Go handler when you control the HTTP hop to one fixed
server. Both examples use synthetic identifiers matching `DEMO-[0-9]{6}`.

## Run the standalone relay

From the checkout on Linux or macOS, follow the [native build prerequisites](go-native.md).
The smoke test starts its own synthetic server and a local relay on port 8787.

```sh
./scripts/build-go-native.sh
(cd bindings/go && CGO_ENABLED=1 go build -tags streamredact_native -o ../../dist/streamredact-mcp ./cmd/streamredact-mcp)
python3 examples/mcp/smoke.py dist/streamredact-mcp
```

A denied call sends zero requests and zero bytes upstream. A safe query arrives
byte for byte. The SSE text result becomes `example [REDACTED]`. To use your own
trusted local server, point your MCP client at `http://127.0.0.1:8787/mcp` and run

```sh
dist/streamredact-mcp -upstream http://127.0.0.1:9000/mcp \
  -policy examples/mcp/policy.json \
  -paths '$.result.content[*].text,$.result.structuredContent.email'
```

Only use this unauthenticated demo with trusted processes on a private machine.
It rejects browser Origin headers and nonlocal Host names. No caller credentials
are forwarded. Do not expose it on a public interface. In an authenticated Go
gateway, mount the [handler](../bindings/go/mcprelay/relay.go) after authorization
and keep the destination under operator control.

```go
// engine is an existing *streamredact.Engine created with NewNative.
handler, err := mcprelay.New(engine, endpoint, []string{
    "$.result.content[*].text", "$.result.structuredContent.email",
})
if err != nil {
    return err
}
mux.Handle("/mcp", handler)
```

### Stateful servers

Add `-sessions` when the upstream assigns a session on initialize. For Go,
use `mcprelay.NewSessionHandler(engine, endpoint, paths, 128, 30*time.Minute)`.
The default handler continues to reject session headers.

1. Initialize without a session ID. The relay requires the upstream to return
   a visible ASCII session ID of 1–256 bytes. It releases a random 256-bit
   alias only after validating the response.
2. Send that alias in `Mcp-Session-Id` on subsequent POSTs. The relay swaps
   the header at the upstream boundary. Missing or malformed IDs return 400.
   Unknown, expired and upstream-invalidated aliases return 404.
3. Send an empty DELETE with the alias to close the upstream session. A
   successful DELETE returns 204. A server declining termination returns 405.
   If the same session is busy, retry after its active request completes (409).

Aliases are process-local bearer values. Keep them private and authorize every
request. Use a dedicated handler per trust domain. Never share the loopback demo
between untrusted users. Restarts lose aliases. The CLI allows 128 live or pending
sessions with a fixed 30-minute lifetime. Expiration is lazy and does not send
a background DELETE. Configure idle expiry on the upstream too. Pending calls
finish before a session can be deleted. Capacity exhaustion returns 503.

### Transport contract

- A subset of [MCP Streamable HTTP](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports).
  POST one JSON-RPC object for initialize, notifications/initialized, ping,
  tools/list or tools/call. Only string and signed 64-bit integer IDs are supported.
  GET returns 405. No SSE resumption, server-initiated calls, compression or redirects.
- Buffer and inspect the entire request before dispatch. Check keys, strings,
  numbers and embedded JSON under the Go inspector limits. A rejected request
  returns an empty 400 or 403. This policy applies to the body. The host owns
  schema validation, tool authorization, credentials and logging.
- Accept JSON or LF/CRLF SSE, discard progress, and return one validated JSON
  reply with the matching ID. SSE metadata never reaches the client. No early
  release. Only text content blocks are supported for tool results. Match
  configured paths, then inspect the complete transformed document. A residual
  hit, malformed result, JSON-RPC error or unsupported response returns an empty
  502. By then the upstream tool may already have executed.
- Requests, JSON replies and transformed replies are limited to 16 MiB each.
  SSE reads at most 16 MiB plus one lookahead byte through the terminal event.
  The upstream timeout is 30 seconds. Each handler admits eight concurrent
  operations and returns 503 on overflow. Tune host limits for available memory.
  The relay checks JSON-RPC fields during the policy scan. It holds the
  transformed reply and one SSE event when applicable. For a trusted
  framed source that permits partial output, the separate RedactJSON API can
  avoid building the full object tree.

## ContextForge

Install `streamredact[contextforge]==0.4.0` in a compatible gateway environment and merge the
[sequential entry](../examples/mcp/contextforge.yaml) into its plugin configuration.
Enable plugins and enforce violations before tool dispatch. In a fresh Python
3.12 environment, test the manager without installing a full gateway.

```sh
python -m pip install 'streamredact[contextforge]==0.4.0'
python -I integration/optional/test_contextforge.py Hooks.test_manager -v
```

The pre-hook checks names and decoded arguments, including keys. It cannot
recover duplicate keys discarded by the host. The post-hook copies text-only
results, masks string values including structured content and metadata, and
denies residual matches. It does not redact headers or binary data. Fields
are independent in 0.3.0. A [0.4.0 option](interceptors.md#joined-text-blocks)
checks text concatenated across blocks. Install `./bindings/python[contextforge]`
to run the complete checkout test file. Set payload and concurrency limits before invoking these
synchronous scans inside async hooks. Validate the tool schema after masking.
Check that gateway caches, logs and other routes cannot bypass the hooks.

The [live test](../integration/optional/test_contextforge_live.py) starts a
ContextForge 1.1.3 HTTP server in a temporary directory with SQLite, a random
development signing key, CPEX 0.1.4 and a loopback REST tool. The denied
`/rpc` call returns `TOOL_DENIED` without contacting the tool. A subsequent safe
call reaches it once and returns masked text. The test enables loopback tool
access only in this disposable subprocess. The Python SDK test separately
uses two MCP 1.30.0 clients, a FastMCP server and the packaged Go relay.
Neither test establishes production readiness for multi-tenant deployments.

## Measurements and checks

[Reproduce the benchmark](../benchmarks/mcp/README.md) before choosing a path.
Local verification used Apple M2, Python 3.12 and Go 1.27.4. The four plugin
tests, seven existing MCP guard tests, four JSON stream tests, standalone smoke
and all seven native Go module packages passed. In the native build environment,
run `./scripts/package-go.sh native` followed by `./scripts/check-mcp-live.sh`
with Python 3.12 on PATH. The latter uses two temporary virtual environments,
requires loopback port 8787 and installs the local Python checkout.

```sh
python -I integration/test_mcp_guard.py
python -I integration/optional/test_json_stream.py
(cd bindings/go && STREAMREDACT_TEST_BACKEND=native go test -race -tags streamredact_native -count=1 ./...)
```
