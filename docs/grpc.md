# Inspect Go gRPC client messages

Use the [client interceptors](../integration/grpc) when your Go application
has the final typed protobuf message. A blocked unary request never invokes
the RPC. A stream already exists before its first send. Each rejected
message adds zero message bytes, but headers and previous messages may have
reached the server. Preflight a complete operation before opening a stream
if no dispatch is acceptable.

## Register both interceptors

The example is a separate Go module. For local development point `ROOT` at
an absolute checkout path and run in your client module.

```sh
go mod edit -replace github.com/anencore94/streamredact/integration/grpc="$ROOT/integration/grpc"
go mod edit -replace github.com/anencore94/streamredact/bindings/go="$ROOT/bindings/go"
go get github.com/anencore94/streamredact/integration/grpc@v0.0.0
```

Create an [engine](go-sdk.md) at startup. Keep it alive until the connection
closes. With `grpcdlp` imported from the module above, gRPC transport credentials
in `creds` and an authenticated service target, register the guard as the last
client interceptor before serialization.

```go
guard := &grpcdlp.Guard{Engine: engine}
conn, err := grpc.NewClient(target,
    grpc.WithTransportCredentials(creds),
    grpc.WithUnaryInterceptor(guard.UnaryClientInterceptor()),
    grpc.WithStreamInterceptor(guard.StreamClientInterceptor()),
)
```

The default extractor recursively scans populated protobuf strings, byte fields
and string map keys. It rejects unknown wire fields and nesting above 64.
Numeric values, RPC metadata, trailers, status details, embedded encodings and
matches spanning fields or messages are outside this check. Limit receive and
send sizes at the transport too. Extracted text is limited to 16 MiB total
and 65,536 fields per message. Do not mutate a message during dispatch.

## Map JSON fields explicitly

Set `guard.Extract` before connecting to replace reflection. Include **both**
request and response types. This example assumes a complete JSON argument
document on each request. Supply your own schema types and import `errors`.

```go
guard.Extract = func(msg any) ([]grpcdlp.Field, error) {
    switch m := msg.(type) {
    case *pb.ChatRequest:
        return []grpcdlp.Field{
            {Text: m.GetPrompt()},
            {Text: m.GetToolArguments(), JSON: true},
        }, nil
    case *pb.ChatReply:
        return []grpcdlp.Field{{Text: m.GetText()}}, nil
    default:
        return nil, errors.New("unmapped message")
    }
}
```

Omitted fields are unchecked. The mapper should be pure, concurrency-safe and
exhaustive. A hit returns PermissionDenied. A missing engine, invalid JSON,
mapper failure or scanner failure returns Unavailable. Configure retry behavior
accordingly. No automatic masking is performed.

Successful transport replies are checked before returning to the application.
A blocked reply resets the destination protobuf. Ignore destination values on
every error, particularly when using a custom codec. An intercepted reply
cannot undo a server action. A blocked send or receive cancels the stream.
Set deadlines and always finish receiving or cancel the RPC.

See [the bufconn tests](../integration/grpc/guard_test.go) for exact server
counts, per-message behavior, escaped JSON and failure cases. Run them with
[the module instructions](../integration/grpc/README.md).
