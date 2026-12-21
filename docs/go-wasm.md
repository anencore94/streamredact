# Embed StreamRedact in Go or JavaScript

An agent reads a public README and sends it to a model. A later tool result ends with `DEMO-123456`. Let the first request through and refuse the second **before** dispatch, including when the caller wants a streamed response. The adapters use the same Rust scanner compiled to WebAssembly. Inspection runs locally without Python, cgo, WASI or an inspection service.

For lower scan latency in a Go application that can use cgo, [link the same scanner natively](go-native.md). Both constructors work with the adapters below. JavaScript uses the WASM build.

Use this development preview when you build your own Go client. For an existing Bifrost server or a kagent deployment where you only control the model URL, see the [HTTP gateway](../integration/gateways.md) and [agent egress guide](../integration/agent-egress.md). This bundle does not change a running gateway, an agent binary or cluster policy.

## Get the tested bundle

Download `streamredact-go-wasm` from a trusted main run of [Go and WebAssembly](../.github/workflows/go-wasm.yml), or build from the repository root with stable Rust, Clippy, rustfmt, Node 24 and Go with toolchain downloads enabled. The test script uses Go 1.27.4 and fetches kagent at a pinned commit. Only tests need a C compiler for Go's race detector.

```sh
rustup target add wasm32-unknown-unknown
./scripts/check-go-wasm.sh
export DLP_DIR="$(cat dist/p2/bundle-path)"
(cd "$DLP_DIR" && shasum -a 256 -c SHA256SUMS)
```

For a downloaded artifact, set `DLP_DIR` to its absolute extraction path and verify the sums. Keep the module and host code together. Checksums detect a damaged copy. Verify the build origin separately. Policies and private sources stay outside the bundle.

The optimized bundle requires a WebAssembly SIMD runtime. Go uses the pinned wazero dependency and CI runs Node 24. To build a scalar module for a host without SIMD, run the `cargo rustc` command from [the verification script](../scripts/check-go-wasm.sh) without its `CARGO_TARGET_WASM32_UNKNOWN_UNKNOWN_RUSTFLAGS` setting. Keep the 64 MiB memory cap and verify the rebuilt module on the target runtime.

## Use the Go scanner

From your application's Go module, use a local replacement. No public Go module version is required. Use Go 1.25+ for the scanner or Go 1.27.4 for the pinned gateway examples. Go fetches third-party dependencies at build time.

```sh
sdk=github.com/anencore94/streamredact/bindings/go
go mod edit "-require=$sdk@v0.0.0" "-replace=$sdk=$DLP_DIR/go"
```

Save as `main.go` in a new Go module to check a match spanning two reads. Run `go mod tidy && go run .` with `DLP_DIR` exported. Expect `blocked [0,11)`. At startup, fail the deployment if scanner construction fails. Reuse the engine and close it after all requests drain.

```go
package main

import (
    "context"
    "fmt"
    "log"
    "os"
    "path/filepath"
    dlp "github.com/anencore94/streamredact/bindings/go"
)

func main() {
    ctx := context.Background()
    wasm, err := os.ReadFile(filepath.Join(os.Getenv("DLP_DIR"), "streamredact_wasm.wasm"))
    if err != nil { log.Fatal(err) }
    policy := []byte(`{"dlp_patterns":["DEMO-[0-9]{6}"]}`)
    engine, err := dlp.New(ctx, wasm, policy, 2)
    if err != nil { log.Fatal(err) }
    defer engine.Close()

    field, err := engine.Begin(ctx)
    if err != nil { log.Fatal(err) }
    defer field.Close()
    for _, chunk := range []string{"DEMO-12", "3456"} {
        if err := field.Push([]byte(chunk)); err != nil { log.Fatal(err) }
    }
    hit, err := field.Finish()
    if err != nil { log.Fatal(err) }
    if hit != nil {
        fmt.Printf("blocked [%d,%d)\n", hit.Start, hit.End)
        return
    }
    fmt.Println("allowed")
}
```

`engine.ScanChunks(ctx, chunks...)` is the one-call equivalent. Keep one goroutine per field. Go and JavaScript copy each push immediately into the module's 64 KiB staging area. The caller can reuse its read buffer. Full blocks are scanned immediately and `Finish` flushes any remaining bytes. A partial push never authorizes forwarding. Only a nil hit **and** nil error authorize release. Hold the full request until every field passes. Set a deadline on the request context. Each engine compiles the module once and allocates 1–32 isolated workers. Each has its own policy and up to 64 MiB of WASM linear memory. More callers wait for a worker. Host copies, runtime code and Go allocations count separately. A trap or cancelled scan invalidates the worker.

## Bifrost Go client

Add the adapter alongside the base replacement above. Bifrost core `v1.18.0` uses a fork of mcp-go. Go only applies replacements in the main module. Review any existing MCP dependency before using this pin.

```sh
go mod edit "-require=$sdk/bifrost@v0.0.0" "-replace=$sdk/bifrost=$DLP_DIR/go/bifrost"
go mod edit -replace=github.com/mark3labs/mcp-go=github.com/maximhq/mcp-go@v0.0.0-20261201222051-03f9d89f8289
```

Import `bifrostdlp "github.com/anencore94/streamredact/bindings/go/bifrost"`. On a dedicated Chat Completions client, append the plugin **last**, after trusted rewrites and before starting the client. Run `go mod tidy` after adding the imports.

```go
cfg.LLMPlugins = append(cfg.LLMPlugins, &bifrostdlp.Plugin{Engine: engine})
client, err := bifrost.Init(ctx, cfg)
if err != nil { return err }
defer client.Shutdown()
```

The [live Bifrost example](../bindings/go/bifrost/plugin_test.go) uses `schemas.LLMPlugin` and a loopback OpenAI provider with a fallback configured. The plugin returns a 403 short circuit with fallbacks disabled on a match or inspection error. It accepts structured text Chat requests and JSON function arguments. Raw bodies, extra parameters, content blocks, unsupported modalities and non-Chat operations are refused. Keep routing, plugins, provider serialization and headers trusted. A separate client or a later rewrite can bypass this check.

### Opt into Responses in a development checkout

To accept OpenAI Responses histories alongside Chat, register this plugin
once in place of the Chat-only plugin. Use the same registration for the
native Rust engine and WASM.

```go
guard := &bifrostdlp.Plugin{Engine: engine}
cfg.LLMPlugins = append(cfg.LLMPlugins, guard.WithResponses())
```

The [live SDK test](../bindings/go/bifrost/responses_test.go) sends regular
and streamed requests to a loopback OpenAI provider. It checks the forwarded
arguments, output and `store: false`. Escaped arguments, malformed arguments,
a protected key in a result and a match after 1 MiB of text all stop before
dispatch. Each denial disables fallback. The plugin checks outgoing requests.
It passes provider replies through unchanged.

Use string messages, function calls with JSON object arguments and string
function outputs. With Bifrost core v1.18.0, messages and function outputs
can also contain a nonempty array of plain `input_text` blocks. Set only
`Type` and `Text` on each block and leave the string alternative unset.

The plugin checks each part separately and all parts concatenated within
one field, including JSON split across parts. Bifrost's OpenAI adapter joins
tool output parts with newlines, so the plugin checks that form too. For
example, `["DEMO-", "123456"]` as two text values can trigger a rule for
`DEMO-123456` even when the actual output would contain a newline. This
conservative check can reject some otherwise harmless splits. Provider
rewrites beyond these forms are outside the guard's scope.

Only `Instructions`, `Store` and `MaxOutputTokens`
are supported in Responses parameters. Omit unused fields. Other block types,
extra parameters, server-side conversation references, raw bodies and opaque
SDK items are refused. On Bifrost core v1.18.0, supported
histories use the [direct field view](go-sdk.md) within its size and field
limits. Otherwise a validated request uses the serialized inspection path.
Both need a complete SDK request in memory. The Chat-only registration continues
to reject Responses. The HTTP front proxy is configured separately.

### Bifrost MCP tool execution

In a development checkout, register the guard on the client that actually
executes tools. Add it last in `MCPPlugins`, after trusted argument rewrites
and before `bifrost.Init`. It can share the native or WASM engine with
the LLM plugin. Keep that engine open until client shutdown.

```go
cfg.MCPPlugins = append(cfg.MCPPlugins, &bifrostdlp.MCPGuard{Engine: engine})
```

The [loopback test](../bindings/go/bifrost/mcp_test.go) uses Bifrost core
v1.18.0 and an MCP Streamable HTTP server. Both `ExecuteChatMCPTool` and
`ExecuteResponsesMCPTool` accept a clean near miss. A match in a decoded
JSON key, escaped value, embedded JSON object or after 1 MiB of padding
returns 403 with no additional tool-server requests or body bytes.
Discovery traffic happens before the measurement.

The guard checks the client and prefixed tool names independently, then
inspects JSON object arguments. Send `{}` for no arguments. It rejects
ambiguous or unsupported tool envelopes and inspection errors. This is a
request blocker. Results, headers, resource and prompt operations pass
through. The LLM plugin separately checks requests to the model. Keep
other plugins and routing trusted, and apply separate checks to other
dispatch paths and logs.

### Bifrost MCP text results

When the caller consumes only text, replace the registration above with
one of the following modes. Both keep the request guard active.

```go
guard := &bifrostdlp.MCPGuard{Engine: engine}
cfg.MCPPlugins = append(cfg.MCPPlugins, guard.WithMaskedResults())
```

| Registration | Clean text | Matched plain text |
| --- | --- | --- |
| `guard.WithBlockedResults()` | Return text | Deny |
| `guard.WithMaskedResults()` with native Rust | Return text | Replace with `[REDACTED]` and recheck |
| `guard.WithMaskedResults()` with WASM | Return text | Deny |

The post-hook inspects the rendered tool text that Bifrost passes to the
SDK caller. It builds a fresh tool message with the call ID and text,
dropping any attached raw MCP result, including structured content and
metadata. Use this only when the caller can discard those fields. The
original SDK message is unchanged. Keep traces and logs separately protected.

A protected call ID, tool error, unsupported output, inspection failure or
remaining match returns a generic 403. Matched JSON objects and arrays
inside text are denied, including matches visible only after decoding.
Plain text is scanned directly. The native [decoded field path](go-native.md#mask-decoded-text)
avoids JSON quoting on ordinary hits. When the input or output could
exceed 16 MiB after escaping, the hook keeps the JSON path to enforce
that encoded limit.
The [SDK test](../bindings/go/bifrost/mcp_test.go) checks each mode on
both API routes. A response denial happens **after the tool ran**. Do not
retry side-effecting calls on this error.

## kagent Go model

For custom kagent Go builds using the ADK v2 model interface, add the base replacement and the model module.

```sh
go mod edit "-require=$sdk/kagent@v0.0.0" "-replace=$sdk/kagent=$DLP_DIR/go/kagent"
```

Import `guard "github.com/anencore94/streamredact/bindings/go/kagent"`. Wrap the kagent model when constructing the agent and give the agent only the guarded model. Run `go mod tidy` after adding the imports.

```go
next, err := models.NewOpenAIModel(ctx, config)
if err != nil { return err }
guarded := &guard.Model{Engine: engine, Next: next}
// Pass guarded as your agent's model.LLM. Never retry an error via next.
```

The [live kagent example](../integration/optional/kagent_wasm.go) exercises the OpenAI Chat model from kagent v1.0.1. The wrapper checks system instructions, contents, serialized config, function arguments and results when the caller begins iterating. It also joins text parts within a content item. It rejects unsupported media. An error ends the iterator before model dispatch. Use plain immutable ADK data until completion. Executable tool objects, their side effects, provider-added data and model responses are outside this check. Guard the tool itself to stop execution.

## JavaScript host

Run as an ES module beside the unpacked files with Node. In a browser, pass trusted WASM bytes to the same factory. Node is the tested host. This example must report a match from byte 0 to 11.

```js
import { readFile } from "node:fs/promises";
import { createScanner } from "./streamredact.mjs";
const bytes = await readFile(new URL("./streamredact_wasm.wasm", import.meta.url));
const scanner = await createScanner(bytes, { dlp_patterns: ["DEMO-[0-9]{6}"] });
const utf8 = new TextEncoder();
scanner.begin();
scanner.push(utf8.encode("DEMO-12"));
scanner.push(utf8.encode("3456"));
console.log(scanner.finish());
```

Keep one active field per scanner. Only `null` from `finish()` permits release. Reject on exceptions and replace the scanner. Feed bytes from one encoding stream to avoid splitting a UTF-16 surrogate pair across separate encodes. A client-controlled browser check alone cannot enforce outbound policy.

## Contract and limits

- A UTF-8 policy fits in 64 KiB. Supported keys are `dlp_patterns`, `dlp_proximity` (two keywords and a byte gap), `dlp_luhn` (zero-based pattern indexes), `dlp_code_sources` (inline strings), `dlp_code_width` (default 64 bytes) and `dlp_rename_tokens`. Use private trusted policy data. Empty policies, unknown keys and invalid rules fail initialization. Cross-turn sessions, comparison normalization, private callbacks and rewriting are outside this ABI.
- Chunk boundaries preserve state within one field up to 16 MiB. The hit has a family (0 for patterns followed by proximity rules, 1 for exact code, 2 for renamed code), zero-based rule or source index and field-relative half-open byte range. The host compares the families' reported candidates by start, family and rule. No cross-field matching is implied.
- Both Go backends use the [same JSON reader](../benchmarks/go-json.md). Go 1.27 builds with `goexperiment.jsonv2` use `encoding/json/jsontext` directly on the input. Earlier Go builds and builds with `GOEXPERIMENT=nojsonv2` use `encoding/json`. Do not mutate the input during inspection. Unescaped strings and numbers can borrow input bytes. Escaped values need decoding and duplicate detection retains object names until the object ends.
- Go `InspectJSON` checks decoded keys, string values and number lexemes independently, including valid embedded JSON objects and arrays. It rejects invalid UTF-8, duplicate keys and trailing values. Limits are 16 MiB per document, 32 MiB cumulative encoded input including recursive decoding, four embedded levels, depth 32 and 65,536 values. [Go SDK adapters](go-sdk.md) inspect supported objects directly and marshal other accepted requests in memory before this check. Bound input sizes before constructing SDK objects. Broad patterns can also match metadata. No decoding of arbitrary encodings or reconstruction of the final network payload is attempted.
- ABI v1 exports `memory`, `dlp_version()`, `dlp_buffer()` and the scanner operations below. Write at most 65,536 bytes to the buffer before `dlp_configure(len)` or `dlp_push(len)`. Use `dlp_begin()` once per field and `dlp_finish()` once after the last push. Check every status. Success is 0, a finish match is 1, errors are negative. Read `dlp_result(0..3)` immediately on a match for family, rule, start and end. Failed configuration discards the old policy. Refresh host memory views after calls. The staging buffer is cleared after use. This is no guarantee of secure erasure of heap data.

## Verification and cost

[Native Rust fixtures](../bindings/wasm/examples/oracle.rs) drive [Go](../bindings/go/engine_test.go) and [Node](../bindings/wasm/test.mjs) through 121 comparisons per host. The two live adapters count HTTP requests and body bytes on a local mock for ordinary and streamed responses. Each allowed call must arrive once. A late denial must add zero calls and zero bytes. These checks exercise SDK clients, without a production deployment or a Kubernetes cluster.

[Paired benchmark results](../benchmarks/embedding.md) cover an allowed log, prose, near-miss source and a 128-file policy. Compare the old and optimized builds with `./scripts/bench-embedding.sh`. For a quick check of the installed bundle, run the following from the unpacked artifact.

```sh
export STREAMREDACT_WASM="$DLP_DIR/streamredact_wasm.wasm"
cd "$DLP_DIR/go"
GOWORK=off GOTOOLCHAIN=go1.27.4 go test -mod=readonly -run '^$' -bench '^Benchmark(Families|Scan)$' -benchtime=300ms -count=3 -benchmem
```

These are field costs. SDK serialization, HTTP, policy compilation and queueing in the wider application require separate measurements. Budget for host memory in addition to WASM linear memory.
