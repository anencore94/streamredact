# Bifrost MCP text masking

[Go benchmark](../bindings/go/bifrost/mcp_test.go) · [All samples](bifrost-text.csv) · [Parity tests](../bindings/go/json_stream_cgo_test.go)

A Bifrost caller already has decoded UTF-8. On a hit, the previous post-hook
quoted the entire string, transformed the JSON root and decoded it again.
A Go CPU profile of the 1 MiB dense case attributed 7.17% of samples to
`json.Marshal` and 9.42% to `json.Unmarshal` (cumulative). The Go profile
also includes runtime work and does not break down the Rust frames.
The candidate borrows the field in Rust, writes replacements directly
to a bounded Go string builder and checks the result before release.

## Local observations

Apple M2, darwin/arm64, Go 1.27.4, native release archive. Median of three
15-operation means in microseconds. The previous hook is `84812cd`.
The Go regexp column uses the candidate run. Each case measures one
decoded field with ASCII input, case-insensitive `DEMO-[0-9]{6}`, literal
`[REDACTED]` and a residual check. Both implementations compare the entire
output to an expected string with a near miss left intact on every iteration.
The native path also checks UTF-8 and embedded JSON. Neither measures
the full SDK, server, network or handler dispatch.

| Field | Hits per block | Go regexp | Previous | Direct |
|---|---:|---:|---:|---:|
| 256 B | 0 | 6.683 | 0.706 | 0.858 |
| 256 B | 1 | 7.642 | 6.456 | 3.675 |
| 256 B | 16 | 7.972 | 7.575 | 4.600 |
| 1 MiB | 0 | 17342.914 | 58.719 | 56.967 |
| 1 MiB | 1 | 36015.506 | 2411.661 | 304.067 |
| 1 MiB | 16 | 41211.389 | 3197.178 | 384.172 |

A block is 256 B for the small case and 1 KiB for the larger case.
The dense 1 MiB case fell from 4,534,123 to 1,049,620 Go-allocated bytes
per call (median). These figures exclude Rust allocations and peak RSS.
The small clean case got slower in this short run. The clean branch
still skips replacement. Sub-microsecond timings are sensitive to noise.

## Reproduction

For the baseline, use the candidate's `mcp_test.go` with the prior checkout.
Rebuild the matching native archive in each checkout. Run from the root.

```sh
./scripts/build-go-native.sh
cd bindings/go/bifrost
export STREAMREDACT_TEST_BACKEND=native
go test -tags streamredact_native -mod=readonly -run '^$' \
  -bench '^BenchmarkMCPText$' -benchtime=15x -count=3 -benchmem .
go test -tags streamredact_native -mod=readonly -run '^$' \
  -bench '^BenchmarkMCPText$/^native$/^1048576$/^16$' -benchtime=2s \
  -cpuprofile=cpu.prof -o text.test .
go tool pprof -top -cum text.test cpu.prof
```

## Short field follow-up

The 256-byte clean result in the earlier 15-operation sample warranted
a longer run. The same machine and [benchmark](../bindings/go/bifrost/mcp_test.go)
now compare `2c46206` with a single native call for fields of up to 64 KiB.
The old path borrowed a worker, opened a stream, copied short reads into
staging, flushed and finalized. The new path borrows the field directly
for pattern policies. Code policies retain their existing matchers.
Longer and fragmented input still uses the incremental API.

| Matches in 256 B | Previous ns/op | Single call ns/op | Go allocs/op before → after |
|---:|---:|---:|---:|
| 0 | 473.6 | 237.0 | 3 → 1 |
| 1 | 2188 | 1746 | 26 → 22 |
| 16 | 2345 | 1870 | 26 → 22 |

These are medians of seven means with 10,000 calls per repeat.
The clean means ranged from 401.1 to 514.2 ns before and 205.6 to
276.8 ns after. This comparison measures the new scan optimization
relative to the prior native bridge. It cannot establish whether the
earlier 15-operation difference was reproducible.
[All samples](bifrost-short.csv) · [Field parity tests](../bindings/go/native_cgo_test.go)

Rebuild the native archive for each revision as above and run in
`bindings/go/bifrost` with `STREAMREDACT_TEST_BACKEND=native`.

```sh
go test -tags streamredact_native -mod=readonly -run '^$' \
  -bench '^BenchmarkMCPText$/^native$/^256$/' -benchtime=10000x -count=7 -benchmem .
```

## Borrowed input and late matches

The native Go bridge can now hand a complete decoded field to Rust's
`replace_field`. Long unchanged spans can reach the private Go string
builder directly during the synchronous call. Small writes stay buffered.
`MaskText` checks UTF-8 on both input and output. Bifrost uses that guarantee
to skip one repeated validation of the output. It still scans the released
bytes and embedded documents for residual matches. The large encoded JSON
fallback retains its own validation.

[All 160 samples](bifrost-borrowed.csv) are operation means in ns. Below
are medians of five means in µs from Apple M2, Go 1.27.4, darwin/arm64.
Before is `4a333da`. Borrowed changes only the Rust bridge. Candidate also
reuses the output validation. The same [benchmark](../bindings/go/bifrost/mcp_test.go)
checks the exact result on every iteration. The late case has one ID ending
at the final byte. The other labels give hits per 256 B block for small
fields or per KiB for the large case.

| Bytes | Fixture | Before | Borrowed | Candidate | Go regexp |
| ---: | --- | ---: | ---: | ---: | ---: |
| 256 | 0 | 0.557 | 0.243 | 0.273 | 3.163 |
| 256 | 1 | 1.120 | 1.070 | 1.075 | 6.476 |
| 256 | 16 | 1.247 | 1.125 | 1.113 | 6.280 |
| 256 | late | 1.101 | 0.984 | 0.971 | 9.409 |
| 1048576 | 0 | 51.700 | 44.652 | 47.129 | 16022.544 |
| 1048576 | 1 | 245.669 | 227.825 | 208.444 | 33705.472 |
| 1048576 | 16 | 364.912 | 368.172 | 328.369 | 36293.886 |
| 1048576 | late | 258.237 | 221.807 | 207.539 | 49587.103 |

Borrowing alone slightly slowed the dense 1 MiB fixture. With both changes,
that case was 10% faster than before. Clean fields skip the replacement path,
so the clean differences indicate run variation. The Go regexp comparison
covers the same plain ASCII fixtures, policy, marker and residual check.
It omits the native guard's UTF-8 and nested document checks. These timings
cover one field, excluding transport and tool execution. They cannot establish
service-level tail latency.

Rebuild the archive for each revision. In `bindings/go/bifrost`, run the
candidate test file against each build with the native tag. For the middle
column apply only the change to `bindings/wasm/src/native/json.rs` on the
baseline. Run the Go reference once on the candidate.

```sh
export STREAMREDACT_TEST_BACKEND=native
for engine in native go_re; do
  for size in 256 1048576; do
    n=10000
    if [ "$size" = 1048576 ]; then
      n=200
      if [ "$engine" = go_re ]; then n=15; fi
    fi
    go test -tags streamredact_native -mod=readonly -run '^$' \
      -bench "^BenchmarkMCPText$/^${engine}$/^${size}$/" \
      -benchtime="${n}x" -count=5 -benchmem .
  done
done
```
