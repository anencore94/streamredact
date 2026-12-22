# Guard Go gRPC client calls

The Go integration in [integration/grpc](../integration/grpc) provides
client-side unary and send-stream interceptors. They run the local StreamRedact
Go SDK and deny before forwarding matching or uninspectable text. It is a
separate Go module that points at this checkout's `bindings/go` with a local
`replace`. No existing SDK code needs changes.

This guard checks message text at the client interceptor boundary. It is not a
gateway, does not add authentication and does not replace server-side
authorization. The server sees every message that the interceptor accepts.

## Register the interceptors

Create one engine at startup from a trusted policy and keep it alive for the
connection. The caller still owns `Engine.Close`.

```go
import (
	dlp "github.com/anencore94/streamredact/bindings/go"
	grpcdlp "github.com/anencore94/streamredact/integration/grpc"
	"google.golang.org/grpc"
)

// engine is a *dlp.Engine created with dlp.New (WASM) or dlp.NewNative.
guard := &grpcdlp.Guard{
	Engine: engine,
	Extract: func(msg any) ([]grpcdlp.Field, error) {
		req, ok := msg.(*pb.ChatRequest)
		if !ok {
			return nil, errors.New("unsupported message")
		}
		return []grpcdlp.Field{
			{Text: req.GetPrompt()},
			{Text: req.GetToolArguments(), JSON: true},
		}, nil
	},
}
conn, err := grpc.NewClient(target,
	grpc.WithTransportCredentials(creds),
	grpc.WithUnaryInterceptor(guard.UnaryClientInterceptor()),
	grpc.WithStreamInterceptor(guard.StreamClientInterceptor()),
)
```

Install the interceptors on the connection that sends protected traffic. Use a
separate connection without them only for deliberately unchecked calls. Keep
`Extract` exhaustive: missing fields or copying only some message fields
silently narrows the policy.

## Map every protected field

`Extract` returns `[]Field`. Each field is inspected independently and is never
concatenated with another field. Set `JSON: true` when `Text` is one complete
JSON document; the SDK then checks decoded keys and strings, including escaped
Unicode and nested tool arguments, and rejects malformed JSON, duplicates and
oversized documents. Plain text fields use the chunk scanner.

When `Extract` is nil, the guard uses protobuf reflection. It scans every
populated `string` and `bytes` field, recursively through nested messages, lists
and maps, and also scans string map keys. Fields are visited in field-number
order, and map entries in key order. Reflection does not inspect unknown
fields, non-string scalar values or JSON escapes. Supply an explicit `Extract`
when bytes need different handling, when JSON fields need `JSON: true`, or when
a non-protobuf message type is used. Reflection fails closed for non-protobuf
messages.

## Fail-closed behavior

| Situation | Returned gRPC status | Server effect |
| --- | --- | --- |
| Request field matches a rule | `PermissionDenied` with fixed text `blocked by DLP policy` | Unary invoker is not called: zero server calls. Stream message is not forwarded and the stream context is canceled. |
| Unary reply field matches | `PermissionDenied` | The call already ran once. A `proto.Message` reply is reset before returning. |
| Nil engine, nil guard, extraction error/panic, unsupported non-protobuf reflection, scanner error, invalid/oversized JSON or field | `Unavailable` with fixed text `DLP scanner unavailable` | Unary invoker is not called for request failures. Unary reply is reset as above. Stream message is not forwarded. |
| Caller context canceled or deadline exceeded | Standard context status | No new dispatch after the check observes it. |

Errors never include field text, hit offsets, extractor error strings or panic
values. The package does not import a logger and does not log message content.
The engine field limit is 16 MiB per field; larger fields fail closed.

## Unary and stream limits

- **Unary requests** are inspected completely before `invoker` runs. A denied
  request performs zero server calls, including connection-level RPC dispatch.
- **Unary replies** are inspected after the single permitted call. Response
  denial can hide the reply and reset protobuf fields, but cannot undo server
  side effects. Non-protobuf reply values cannot be reset generically.
- **Send streams** inspect each `SendMsg` message before forwarding that
  message. The stream is already open; earlier accepted messages were already
  delivered and may have caused server-side effects. A denied message is not
  forwarded, the derived stream context is canceled, and later `SendMsg` calls
  return the same denial.
- **Per-message only.** Stream inspection does not buffer or inspect the whole
  stream. A match split across two messages is not found, and there is no
  correlation across messages. If an application requires whole-stream
  inspection or zero dispatch for a denied stream, preflight the complete
  payload above gRPC or use a unary RPC.
- **Receive streams are not inspected.** `RecvMsg` only releases the derived
  cancel function on exit. Server-streaming and bidirectional server replies
  need a separate egress check or unary response check.
- **Masking is intentionally not provided.** Rewriting arbitrary protobuf
  messages from a text mapping is lossy and can leave unknown fields, bytes,
  oneofs or duplicate representations untouched. Fail closed instead. If a host
  needs masking, transform complete typed fields before sending, then check the
  final accepted bytes again.

## Verify with bufconn

Tests use a real `bufconn` gRPC server and client with a synthetic policy
`DEMO-[0-9]{6}`. They cover zero server calls for denied unary requests, clean
unary controls, unary reply denial and reset, fail-closed engine/extractor
failures without content leakage, explicit JSON mapping, reflection over nested
strings and map keys, stream per-message denial, cross-message non-correlation,
and stream guard misconfiguration before server dispatch.

Build the scanner fixture, then run from the repository root:

```sh
STREAMREDACT_WASM="$PWD/bindings/wasm/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm" \
  go test -count=1 -v ./integration/grpc
```

Or use the native tagged backend:

```sh
STREAMREDACT_TEST_BACKEND=native \
  go test -tags streamredact_native -mod=readonly -count=1 -v ./integration/grpc
```

Tests skip with a message if neither a WASM path nor the native backend is
selected. Generate `go.sum` with `go mod tidy` in `integration/grpc` before
running in a clean environment.
