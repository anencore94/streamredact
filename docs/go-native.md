# Link the Rust scanner into a Go agent

An agent reads a repository in small chunks and sends a tool result to a model. A public file can pass. A restricted ID split between two reads must block the request before the first provider byte. Use `NewNative` to run the scanner in process without loading a WASM file. Both Go constructors return `*streamredact.Engine`. The existing Bifrost and kagent adapters take either one.

## Choose a build

| Constructor | Build and runtime | Trade-off |
| --- | --- | --- |
| `New(ctx, wasm, policy, workers)` | [Portable WASM guide](go-wasm.md). Works with `CGO_ENABLED=0`. | Isolated instances with a 64 MiB linear memory cap per worker and interruptible execution. |
| `NewNative(ctx, policy, workers)` | Compile with cgo, a matching Rust archive and `-tags streamredact_native`. No Rust installation or WASM module at runtime. | Direct Rust execution in the host address space. No WASM sandbox or hard linear memory cap. |

Pick a backend at application startup. A binary without native support returns `ErrUnavailable` from `NewNative`. A tagged build without the archive fails to link. Treat errors and matches as a refusal. Never retry on an unchecked route.

## Install and verify

Download a `streamredact-go-native-<OS>-<architecture>` artifact from a trusted main run of [Go and WebAssembly](../.github/workflows/go-wasm.yml). CI builds for macOS arm64 and Linux x86-64 on Ubuntu 24.04 with glibc. Match the build OS, CPU and C toolchain to your target. Check `BUILD` and verify the checksums in the **extracted** directory. For older glibc or a different supported host, build on that host. The archive is static. Your Go executable may still use system libraries such as libc.

```sh
export DLP_DIR=/absolute/path/to/extracted-bundle
(cd "$DLP_DIR" && cat BUILD && shasum -a 256 -c SHA256SUMS)
```

From a new directory with Go 1.25+ and a C compiler, create a standalone module. The two pinned gateway examples use Go 1.27.4.

```sh
go mod init example.invalid/localagent
sdk=github.com/anencore94/streamredact/bindings/go
go mod edit "-require=$sdk@v0.0.0" "-replace=$sdk=$DLP_DIR/go"
```

Save this as `main.go`. Run `go mod tidy` and then `CGO_ENABLED=1 go run -tags streamredact_native .`. Expect `blocked [0,11)`. [CI runs this exact example](../scripts/check-embedding-examples.sh) with the staged archive and no WASM file.

```go
package main

import (
    "context"
    "fmt"
    "log"
    dlp "github.com/anencore94/streamredact/bindings/go"
)

func main() {
    ctx := context.Background()
    policy := []byte(`{"dlp_patterns":["DEMO-[0-9]{6}"]}`)
    engine, err := dlp.NewNative(ctx, policy, 2)
    if err != nil { log.Fatal(err) }
    defer engine.Close()
    hit, err := engine.ScanChunks(ctx, []byte("DEMO-12"), []byte("3456"))
    if err != nil { log.Fatal(err) }
    if hit != nil {
        fmt.Printf("blocked [%d,%d)\n", hit.Start, hit.End)
        return
    }
    fmt.Println("allowed")
}
```

For a live stream, use `field, err := engine.Begin(ctx)`, check the error, immediately defer `field.Close()`, call `field.Push(data)` on each read and check `field.Finish()` after the last read. Give each field one owner. The caller may reuse a buffer as soon as `Push` returns. Keep the request private until all fields have passed.

## Use in an agent or gateway

1. Follow the [Bifrost client registration](go-wasm.md#bifrost-go-client) or [kagent model wrapper](go-wasm.md#kagent-go-model) instructions in the same module. Keep the adapter dependencies and Go module replacements in your application's main module.
2. Construct `engine` with `NewNative` above. Register `&bifrostdlp.Plugin{Engine: engine}` after trusted rewrites or give the agent `&guard.Model{Engine: engine, Next: next}`. Build the application with `CGO_ENABLED=1 go build -tags streamredact_native .`.
3. Use the [Bifrost integration test](../bindings/go/bifrost/plugin_test.go) and [kagent probe](../integration/optional/kagent_wasm.go) as examples. They assert zero additional HTTP calls and body bytes for blocked ordinary and streamed requests. Both exercise SDK clients against loopback providers. Stock gateway binaries, other routes, downstream rewrites and tool execution require separate controls.

## Inspect a Chat document

For an already serialized request, call `engine.InspectJSON(ctx, body)` and allow dispatch only on a nil error. Keep the request bytes immutable until the call returns. Both Go adapters [inspect common SDK objects directly](go-sdk.md) and use this method on their compatibility path. On the tested Go 1.27.4 build the decoder reads plain strings and numeric tokens directly from the input. Escaped strings use document-local storage. Direct inspection still leaves the SDK responsible for final provider serialization. See [JSON measurements](../benchmarks/go-json.md) and [input limits](go-wasm.md#contract-and-limits).

## Lifetime and limits

- The [policy schema and input limits](go-wasm.md#contract-and-limits) match the WASM host. A policy must fit in 64 KiB and each field in 16 MiB. Invalid or unsupported policies fail at construction. Stay within trusted local policy data.
- Native workers share the compiled policy and keep independent scan state. Use 1–32 workers. An active field occupies one worker until finish, error or close. A waiting caller can time out. Always call `Engine.Close` when the application drains to free native resources.
- In a checkout with a matching rebuilt archive, native `ScanChunks` borrows a single input slice up to 16 MiB in one synchronous call if the context has no cancellation channel. With a cancelable context it only does this up to 64 KiB. Keep cancellation enabled for request handlers. The streaming path lends full 64 KiB blocks and batches smaller reads in a reusable scratch buffer of up to 64 KiB per worker. Rust never retains Go pointers. Context cancellation is cooperative at block boundaries and around completion. It cannot interrupt an in-flight Rust call. Rust panics are caught at the FFI boundary. Process crashes and memory exhaustion remain host risks.
- Native allocations are outside the Go heap. Go's allocation counts do not include Rust allocations. [Compare field scans and JSON costs](../benchmarks/go-native.md) before choosing a worker count.

## Build from source

Use a native macOS or GNU/Linux toolchain. From the repository root with Rust, Go and a C compiler, run the first two commands for a local archive. Build the application using the local `bindings/go` module. The complete verification script also needs Node 24, Clippy, rustfmt, the WASM target, Go toolchain downloads and a pinned kagent source checkout or network access.

```sh
rustup component add llvm-tools-preview
./scripts/build-go-native.sh
rustup target add wasm32-unknown-unknown
./scripts/check-go-native.sh
export DLP_DIR="$(cat dist/native/bundle-path)"
```

The script removes embedded LLVM bitcode from the archive with Rust's LLVM tools, preserving machine code and cgo linker checks. A generated digest forces the Go build cache to see a changed library. The verification script compares both backends, exercises cgo pointer checks, the race detector and live adapters, then installs the staged bundle in a fresh Go module.

## Mask a JSON stream

In a checkout with the native archive built, a relay can redact two fields on user messages while preserving assistant messages and the original JSON formatting. Use a native engine configured for regex, proximity or checksum patterns. The input is one complete framed document on a blocking reader. The Go wrapper marshals the small trusted selector configuration, and passes the document through the Rust reader without unmarshaling it in Go.

```go
engine, err := streamredact.NewNative(ctx, []byte(`{"dlp_patterns":["DEMO-[0-9]{6}\\b"]}`), 1)
if err != nil { return err }
defer engine.Close()
report, err := engine.RedactJSON(ctx, src, dst, streamredact.JSONOptions{
    Paths: []string{"$.messages[*].content", "$.messages[*].name"},
    Replacement: "[ID]",
    When: &streamredact.SiblingCondition{Key: "role", Value: "user", MaxObjectBytes: 65536},
})
if err != nil { return err }
log.Printf("fields=%d replacements=%d", report.Fields, report.Replacements)
```

Omit When to avoid object buffering. The condition requires exactly one string sibling. Invalid selectors and policies containing code or rename indexes fail. The serialized options must fit 64 KiB. The WASM engine returns ErrUnavailable for this method. No backend switch occurs.

A call leases one worker. Keep callbacks independent of that pool. Supply trusted blocking readers and writers that respect Go buffer lifetimes. The adapter checks cancellation between I/O calls and cannot interrupt a blocked callback. Flush the destination after success and discard partial files on error. For zero bytes on denial use the separate whole-request inspection before dispatch. Run the JSONStream tests with the native build tag and race detector.

## Mask decoded text

With a matching native archive from the checkout,
`masked, count, err := engine.MaskText(ctx, text)` replaces matching
spans with `[REDACTED]` and returns the number of replacement groups.
Unchanged text returns zero. Invalid UTF-8, oversized input or output
(over 16 MiB), unsupported code policies and cancellation return an error
without partial text. WASM returns `ErrUnavailable`.

This is a transformation on one plain string. Inspect embedded documents
separately and recheck the final text against your policy before release.
See the [Bifrost result guard](go-wasm.md#bifrost-mcp-text-results) for
an example with both checks.
