# Go field scans and Chat inspection

These measurements predate the [Go JSON reader optimization](go-json.md). The newer benchmark isolates that change and uses the same field scanner.

A coding agent reads a file in 4 KiB chunks. Before publishing a tool result it must catch a restricted ID even if the last byte completes the match. The [native Go binding](../docs/go-native.md) links Rust with cgo. The [portable Go binding](../docs/go-wasm.md) runs the same scanner in a SIMD-enabled WASM module. Both use the same Go field and JSON interfaces.

## Reproduce

Install the toolchains in the [build guide](../docs/go-native.md#build-from-source). Use a Python environment with `psutil`. Run from the repository root.

```sh
./scripts/check-go-native.sh
PYTHON=python3 ./scripts/bench-go-native.sh
```

The [driver](../scripts/bench-go-native.sh) prints a unique directory under `dist/`. It builds **one** Go test executable. The backend selector is test-only. The [field benchmarks](../bindings/go/engine_test.go) and [policy, JSON and load fixtures](../bindings/go/profile_test.go) check every verdict. Neither constructor nor policy compilation is timed. No network, model inference, HTTP proxy, Python callback or tool execution is included.

Measured on an Apple M2, macOS arm64, Rust 1.100.0 and Go 1.27.4 with four Go execution contexts. The raw revision label records the working tree based on `21797f3` with the native binding under test. The timings below are medians of three Go benchmark means per case, targeting 300 ms each. These are synthetic, repeatedly scanned buffers that can stay in cache. Use them to compare hosts on this machine. Measure real traffic before sizing a deployment.

## Cost per operation

| Workload | WASM ms | Native ms | Speedup |
| --- | ---: | ---: | ---: |
| Regex only, 1 MiB log | 0.4642 | 0.0332 | 14.0× |
| Mixed, 1 KiB log | 0.0127 | 0.0010 | 12.7× |
| Mixed, 64 KiB log | 0.2143 | 0.0081 | 26.5× |
| Mixed, 1 MiB log | 3.4512 | 0.1282 | 26.9× |
| Mixed, 1 MiB log in 4 KiB reads | 3.4846 | 0.1749 | 19.9× |
| Mixed, 1 MiB prose | 7.8196 | 0.6498 | 12.0× |
| Mixed, 1 MiB source with near misses | 17.6096 | 0.9670 | 18.2× |
| 128 reference snippets, 1 MiB source with near misses | 16.3859 | 0.9763 | 16.8× |
| Chat JSON, 1 KiB allowed tool result | 0.0544 | 0.0154 | 3.5× |
| Chat JSON, 64 KiB allowed tool result | 0.3504 | 0.1213 | 2.9× |
| Chat JSON, 1 MiB allowed tool result | 4.9978 | 1.8021 | 2.8× |
| Chat JSON, 1 MiB tool result with a final match | 5.0633 | 1.5619 | 3.2× |

Fields use one caller read unless noted. The mixed policy combines regular expressions, a Luhn check, proximity and code matching with consistent renames. The 128-snippet case also changes the window and rename thresholds. It is a separate workload. The Chat case runs `InspectJSON` over a user message, a tool call with JSON arguments and a tool result. Sizes refer to the result alone.

For the mixed 1 MiB log, Go reported 3,496 bytes in 90 allocations per field with WASM and 56 bytes in two allocations with native Rust. For allowed Chat JSON the figures were 7,358,836 and 7,344,248 bytes respectively. The Go decoder and field extraction still have substantial cost. Go heap counters exclude Rust allocations and do not describe total process memory. See [WASM samples](results/go-native/wasm.txt) and [native samples](results/go-native/native.txt).

## Sustained field scans

Each row uses an isolated warmed process running the mixed policy on a 1 MiB field in 4 KiB reads for three seconds. Each worker issues its next request immediately after completion. The [sampler](native.py) takes RSS readings about every 10 ms. CPU time includes all process threads. Sampled RSS includes the runtime and input and can miss short peaks. [Raw observations](results/go-native/load.json) include counts, p99, CPU and idle RSS.

| Field | Workers | Backend | Fields/s | p50 ms | p95 ms | CPU ms/field | Peak RSS MiB |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| Log | 1 | WASM | 275 | 3.578 | 3.967 | 3.765 | 40.2 |
| Log | 1 | Native | 5,379 | 0.174 | 0.234 | 0.183 | 10.9 |
| Log | 4 | WASM | 966 | 4.006 | 5.063 | 3.999 | 46.6 |
| Log | 4 | Native | 18,277 | 0.185 | 0.414 | 0.209 | 15.3 |
| Source | 1 | WASM | 58 | 16.964 | 17.966 | 17.354 | 40.6 |
| Source | 1 | Native | 949 | 0.988 | 1.152 | 1.016 | 11.3 |
| Source | 4 | WASM | 193 | 20.429 | 23.737 | 20.383 | 47.4 |
| Source | 4 | Native | 3,400 | 1.038 | 1.869 | 1.213 | 12.8 |

The [CI workflow](../.github/workflows/go-wasm.yml) runs shorter timing and allocation probes on macOS and Linux. It checks correctness on both platforms. Shared-runner timings are informational. The local [verification script](../scripts/check-go-native.sh) also passed 121 comparisons with the Rust oracle and 144 direct WASM/native comparisons. Real Bifrost and kagent Go clients sent each clean control once. Denials added zero requests and zero body bytes in ordinary and streaming modes.

## Complete native fields

When the entire field is already available and the context has no cancellation
channel, the Go host can lend one slice to Rust. A pattern hit near the start
can return without crossing the Go/Rust boundary for every remaining block.
Code and rename policies still use 64 KiB internal steps to resolve the first
hit across families. Cancelable contexts retain the existing block checks.
Use the application's original context throughout.

[All samples](go-complete.csv) compare `775a89e` with this checkout on
Apple M2, Go 1.27.4 and native Rust. Each entry below is the median of five
100-call means in µs. The [benchmark](../bindings/go/native_cgo_test.go)
checks the rule, family, and byte offsets on every hit. A near miss ends in
`DEMO-12345X` and has hit offset -1. Inputs are reused, so these results
measure warm buffers and exclude network, policy compilation and decoding.

| Bytes | Outcome | Background before → after | Cancelable before → after |
| ---: | --- | ---: | ---: |
| 65537 | Last ID | 2.024 → 1.586 | 2.087 → 2.095 |
| 1048576 | Near miss | 25.465 → 19.341 | 22.416 → 23.087 |
| 1048576 | First ID | 0.838 → 0.173 | 0.883 → 0.900 |
| 1048576 | Last ID | 20.061 → 14.949 | 19.152 → 19.863 |
| 16777216 | Near miss | 308.441 → 213.930 | 306.309 → 308.555 |
| 16777216 | First ID | 8.518 → 0.193 | 7.855 → 7.708 |
| 16777216 | Last ID | 305.969 → 216.736 | 309.043 → 304.630 |

Early hits read only a prefix. Dividing the full input size by their time
would overstate scan throughput. Large cancelable controls varied by up to
4%. The 256 B near miss rose from 288 to 333 ns with a background context
and 243 to 359 ns with cancellation. The short samples are noisy and do
not establish a small-field speedup.

Use the candidate benchmark on both checkouts. Rebuild each archive with
`./scripts/build-go-native.sh`. From `bindings/go`, run

```sh
go test -tags streamredact_native -mod=readonly -run '^$' \
  -bench '^BenchmarkNativeComplete$' -benchtime=100x -count=5 -benchmem .
```
