# OpenTelemetry Collector logs processor

This alpha Go component runs StreamRedact's Rust WASM scanner inside a custom
Collector. It makes no network calls. Stock Collector images do not include it.

Build the scanner and exercise the real processor factory from the checkout root.

```sh
rustup target add wasm32-unknown-unknown
cargo build --manifest-path bindings/wasm/Cargo.toml --locked --target wasm32-unknown-unknown --release
(cd integration/collector && go test -race -mod=readonly ./...)
```

In your custom Collector module add both local replacements (using absolute
checkout paths). The module uses the processor API v1.48.0.

```sh
go mod edit -replace github.com/anencore94/streamredact/integration/collector="$ROOT/integration/collector"
go mod edit -replace github.com/anencore94/streamredact/bindings/go="$ROOT/bindings/go"
go get github.com/anencore94/streamredact/integration/collector@v0.0.0
```

Import `github.com/anencore94/streamredact/integration/collector` and add
`factory := collector.NewFactory()` to the initialized processor map with
`factories.Processors[factory.Type()] = factory`. Mount the built
`bindings/wasm/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm`
and a reviewed [Go policy](../../docs/go-wasm.md) read-only.
For a synthetic check use `{"dlp_patterns":["DEMO-[0-9]{6}"]}`.

```yaml
processors:
  streamredact:
    wasm_file: /etc/otel/streamredact_wasm.wasm
    policy_file: /etc/otel/policy.json
    mode: mask
service:
  pipelines:
    logs:
      receivers: [otlp]
      processors: [streamredact]
      exporters: [otlphttp]
```

Define your own receiver and exporter. Guard every export branch after
enrichment and before external buffering. Verify with a test collector that
`DEMO-123456` becomes `[REDACTED]` and that public fields survive.

- Default `block` rejects a whole batch on the first hit with a permanent
  error. No records from it reach the next consumer. Keep batches small.
- `mask` replaces entire matching values with strings, including nested map
  and array values, byte fields, numeric scalars, event names and severity text.
  Types can change. Matching attribute keys, instrumentation scope identity
  and schema URLs reject the batch in both modes.
- Resource, scope and record attributes and log bodies are scanned one field
  at a time. IDs, timestamps, flags, numeric severity and transport metadata
  are outside this check. No decoding of embedded formats or matching across
  fields. Traces and metrics require separate controls.
- Limits per batch are 8 MiB of scanned field data, 65,536 traversal steps
  (values, keys and scalar checks) and nesting depth 32. Overflows reject the
  batch. Set receiver limits too, since OTLP decoding precedes this processor.
- Scanner errors return without calling the next consumer. A retry can see
  partially masked input. No original data is included in processor errors.
