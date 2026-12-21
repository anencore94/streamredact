# Inspect a Go SDK request before dispatch

A coding agent reads a file, then passes the result to a model along with the tool arguments. A public file must reach the model once. An identifier in an argument, an object key, a fallback model name or the last bytes of a result must stop ordinary and streamed requests before dispatch.

## Use the adapters

Build a [native Rust engine](go-native.md) or [WASM engine](go-wasm.md). Keep one engine for the lifetime of the application. The existing [Bifrost plugin](go-wasm.md#bifrost-go-client) and [kagent wrapper](go-wasm.md#kagent-go-model) select direct inspection automatically. No flags or changes to policy files are required. Both constructors support the same SDK logic.

For example, register the plugin **last** on a dedicated Bifrost Chat client, after all trusted rewrites.

```go
cfg.LLMPlugins = append(cfg.LLMPlugins, &bifrostdlp.Plugin{Engine: engine})
```

For kagent, give the agent the guarded model and consume its response iterator. The check runs when iteration starts, so it sees earlier edits to the request.

```go
guarded := &guard.Model{Engine: engine, Next: next}
for response, err := range guarded.GenerateContent(ctx, request, stream) {
    if err != nil { return err }
    consume(response)
}
```

Keep the request immutable during inspection and dispatch. Do not retry a refusal on a different route. The SDK still serializes an allowed request for its provider. Other plugins, downstream rewrites and clients outside the wrapper require separate controls.

## Which requests skip intermediate serialization?

| Adapter | Direct inspection | Uses the original JSON inspection |
| --- | --- | --- |
| Bifrost core v1.18.0 | Text Chat messages, names, tool IDs and calls, JSON argument strings, refusal and reasoning fields, model and fallback metadata | Non-nil Chat parameters, annotations, reasoning details, additional tool metadata and raw context |
| Bifrost core v1.18.0 [opt-in Responses](go-wasm.md#opt-into-responses-in-a-development-checkout) | String messages, plain `input_text` blocks (pinned SDK only), function arguments and text results, IDs, status, instructions, max output tokens, store flag and fallbacks | Validated histories exceeding the view budget or without the exact SDK pin. [Measurements](../benchmarks/bifrost-responses.md) |
| kagent with ADK v2.6.0 and GenAI v1.77.0 | Text parts, function calls and responses with plain string maps, role, model, thought flag, empty config or a simple system instruction | Heterogeneous maps, partial arguments, other generation settings, tool declarations and additional media metadata |

The original validation remains first. For example, Bifrost raw request bodies and unsupported modalities are still refused. The adapter checks module versions from Go build information at startup. Missing build information, a replaced SDK or a different version selects the original serializer. A changed SDK needs a fresh projection review and compatibility tests before enabling direct inspection.

The [field view](../bindings/go/internal/sdk/view.go) uses read-only Go string storage for the duration of the call. It visits the same ordered keys and scalar fields as the pinned serializer. Bifrost Responses checks adjacent text blocks together and checks tool output with newline separators. kagent also scans text parts together within one content to catch split matches. Valid JSON objects and arrays inside strings still go through the [shared JSON reader](../bindings/go/internal/inspect/json.go), including duplicate-name checks, recursion and value limits.

To avoid ambiguous size accounting, the direct path reserves up to six bytes per input byte plus 16 bytes per JSON value. If that would exceed 16 MiB, the view contains over 2,048 values, a tool map exceeds 256 entries, or an input string is invalid UTF-8, the adapter checks the actual serialized representation. These are selection thresholds. The existing document limits still apply. Only a successful check permits dispatch. A match, cancellation, scanner error or invalid document never triggers a second inspection route.

## Verify before deployment

Run `./scripts/check-go-native.sh` and `./scripts/check-go-wasm.sh` from the repository root. The [Bifrost](../bindings/go/bifrost/fields_test.go) and [kagent](../bindings/go/kagent/fields_test.go) tests compare the ordered field sequence against SDK serialization and exercise fallback decisions. Loopback tests use actual clients to count requests and body bytes. The [SDK measurements](../benchmarks/go-sdk.md) include a separate serialized baseline, memory use, throughput and latency.
