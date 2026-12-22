# StreamRedact Go gRPC client interceptors

Client-side unary and send-stream interceptors for `google.golang.org/grpc`
on the local Go SDK. The module in `integration/grpc` is separate from the core
Go module and replaces the SDK with `../../bindings/go` for this checkout.

Full usage, mapping rules, fail-closed statuses and stream limits are in
[docs/grpc.md](../../docs/grpc.md).

## Run the bufconn tests

Build the WASM scanner first as described in the repository Go guides, then
point `STREAMREDACT_WASM` at it. With a native scanner build, set
`STREAMREDACT_TEST_BACKEND=native` and pass the `streamredact_native` tag.

```sh
STREAMREDACT_WASM="$PWD/bindings/wasm/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm" \
  go test -count=1 -v ./integration/grpc
```

Tests that receive neither setting skip with a message rather than claiming a
scanner result.
