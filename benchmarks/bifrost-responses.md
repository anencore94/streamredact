# Bifrost Go Responses inspection

[Raw means and Go heap allocations](bifrost-responses.csv) · [Fixtures and reference check](../bindings/go/bifrost/responses_test.go)

On Apple M2, macOS arm64, Go 1.27.4, Bifrost core v1.18.0 and the native
engine, compare the same immutable request and mixed policy with and without
intermediate JSON serialization. Both paths validate the SDK shape and check
the verdict on every iteration. Times exclude request construction, final
provider encoding, transport and inference. The original JSON path remains
available for larger or unpinned inputs after shape validation.

Results are the median of three Go benchmark means per arm. The escaped
fixture includes a newline every eight bytes. Denials end a run of x bytes
with a protected ID. Differences between cases include the input distribution.

| Result bytes | Case | Serialized µs | Direct µs | Speedup |
| ---: | --- | ---: | ---: | ---: |
| 1024 | allow | 27.93 | 16.12 | 1.73× |
| 1024 | escaped | 33.21 | 16.22 | 2.05× |
| 1024 | deny | 27.91 | 16.31 | 1.71× |
| 65536 | allow | 196.88 | 23.72 | 8.30× |
| 65536 | escaped | 457.42 | 23.67 | 19.32× |
| 65536 | deny | 346.99 | 164.85 | 2.10× |
| 1048576 | allow | 2755.54 | 151.19 | 18.23× |
| 1048576 | escaped | 7187.85 | 165.15 | 43.52× |
| 1048576 | deny | 5470.42 | 2887.76 | 1.89× |

## Concurrent clean 1 MiB result

One three-second closed-loop sample per process using the same compiled
test binary. The driver keeps up to the last 16,384 timings per worker.
CPU seconds include user and system time for the whole process. Peak RSS
includes the Go runtime and native engine. More completed requests can
increase total CPU time. This short run cannot establish sustained capacity.

| Workers | Path | Completed | Samples | p50 µs | p95 µs | p99 µs | CPU s | Peak RSS MiB |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | json | 1092 | 1092 | 2713.33 | 2954.75 | 3287.92 | 3.85 | 45.36 |
| 1 | direct | 19673 | 16384 | 148.04 | 172.71 | 192.12 | 3.04 | 30.16 |
| 4 | json | 3029 | 3029 | 3627.92 | 4864.00 | 7251.00 | 10.34 | 372.47 |
| 4 | direct | 70230 | 65536 | 165.46 | 186.96 | 264.79 | 12.03 | 32.58 |

## Reproduce on macOS

Run from the checkout with the [native prerequisites](../docs/go-native.md#build-from-source).
The timing command uses the macOS version of time.

```sh
./scripts/build-go-native.sh
cd bindings/go/bifrost
export STREAMREDACT_TEST_BACKEND=native
dir=$(mktemp -d)
go test -mod=readonly -tags streamredact_native -c -o "$dir/resp.test" .
"$dir/resp.test" -test.run '^$' -test.bench '^BenchmarkResponses$' -test.benchmem -test.benchtime 200ms -test.count=3
for n in 1 4; do
  for path in json direct; do
    STREAMREDACT_LOAD="$n" STREAMREDACT_DURATION=3s STREAMREDACT_SDK_PATH="$path" \
      /usr/bin/time -l "$dir/resp.test" -test.run '^TestResponsesLoad$' -test.v
  done
done
rm "$dir/resp.test"
rmdir "$dir"
```

## Long identifier cost

The denial above ends a 1 MiB run of `x` bytes with a protected ID.
A near miss at the same position cost almost as much. With the original
native engine, keeping the mixed policy but disabling rename detection
reduced the field-only denial from 2923 to 85 µs. The rename lexer spent
time looking for token boundaries and visiting an oversized word byte by
byte. The optimized lexer checks complete 64-byte blocks for ASCII word
bytes. It retains the overflow state and hands the first block containing
a delimiter to the ordinary lexer. The full policy stays enabled.

[All three runs per arm](long-fields.csv) · [Go fixtures](../bindings/go/profile_test.go) ·
[Boundary tests](../tests/renames.rs)

| 1 MiB direct Bifrost SDK path | Before µs | After µs |
| --- | ---: | ---: |
| Clean log | 159.98 | 150.69 |
| Newline every eight bytes | 162.65 | 163.01 |
| Protected ID after a long word | 2851.31 | 172.27 |

This is a new paired run on the same M2. The 16.55× improvement applies
to this long-word denial. Ordinary logs have frequent boundaries. In the
field-only tests, a final hit in ordinary logs rose from 119.79 to 122.12 µs.
The control with rename detection disabled also varied between builds.
These numbers describe local inspection and exclude provider I/O.

Use the same benchmark files for both builds. Start with the baseline
at d77b67c plus the new Go benchmark, then repeat with the optimized Rust
source. Run each from the repository root with the native toolchain.

```sh
./scripts/build-go-native.sh
export STREAMREDACT_TEST_BACKEND=native
(cd bindings/go && go test -tags streamredact_native -run '^$' -bench '^BenchmarkLongFields$' -benchmem -count 3 -benchtime 100ms .)
(cd bindings/go/bifrost && go test -tags streamredact_native -run '^Test(LiveCore|ResponsesCore|ResponsesFieldParity)$' -bench '^BenchmarkResponses$/(allow|deny|escaped)/1048576B/direct' -benchmem -count 3 -benchtime 200ms .)
```

The CSV reports the median of three benchmark means. The field-only rows
vary the seed (logs, a repeated letter, mixed alphanumeric identifiers or
punctuation), hit position and policy. Each iteration checks the decision
and exact offsets. The no-rename arm only isolates the cost of that detector.

## Multipart tool outputs

The [pinned Go plugin](../docs/go-wasm.md#opt-into-responses-in-a-development-checkout)
checks each part, then both the concatenation and the OpenAI adapter's
newline-joined output. Compare the first buffered implementation
(`632fb25`) with the borrowed path introduced here. Both use the same
[mixed policy](../bindings/go/internal/sdktest/suite.go) and check each
verdict. These are local SDK inspection costs on the same M2 and Go
version as above. Each cell is the median of three Go benchmark means
([raw data](bifrost-parts.csv)). Heap bytes measure Go allocations per
operation, excluding native allocations.

| Case | Buffer µs | Borrow µs | Buffer B/op | Borrow B/op |
| --- | ---: | ---: | ---: | ---: |
| short | 16.74 | 16.01 | 1872 | 1872 |
| large | 498.81 | 429.12 | 1058894 | 2032 |
| escape | 513.17 | 444.86 | 1058886 | 2033 |
| split | 351.54 | 304.16 | 1058878 | 2008 |
| json | 4282.34 | 4277.24 | 1060023 | 1060024 |

The short case has 11 bytes across two output blocks. The other cases
are approximately 1 MiB. Plain words, newline-heavy text and a protected
ID split between blocks use borrowed chunks. Short inputs and JSON
objects spanning blocks still need the buffered path in this implementation.
Small differences on those controls can be run-to-run noise. The JSON
case includes nested validation and remains expensive.

Run at both revisions from the same native build as above in
`bindings/go/bifrost` with `STREAMREDACT_TEST_BACKEND=native`:

```sh
go test -p 3 -tags streamredact_native -mod=readonly -run '^Test(TextParts|JoinedBoundaries|Responses)' \
  -bench '^BenchmarkTextParts$' -benchmem -benchtime 250ms -count=3 .
```

## Embedded JSON across text blocks

A CPU profile of the 1 MiB JSON case at `c38dc10` attributed 60.6% of
samples cumulatively to `encoding/json.Valid`. The first block ends inside
a long string. The concatenation completes a valid JSON object. The OpenAI
wire form adds a literal newline inside the string. Checking all three
with a general parser repeatedly traversed the same payload.

The [container check](../bindings/go/internal/inspect/container.go) rejects
impossible closing delimiters before syntax validation and recognizes
compact objects and arrays containing one plain string of total document
size at least 4096 bytes. Escaped or more complex inputs still use
`encoding/json`. The Go 1.27 jsonv2 reader borrows tokens for the same
shape. All keys and values still go through the regular inspection walker.

Run the multipart command above at `c38dc10`, `2faa5bf` and this revision.
The table shows medians of three Go benchmark means in microseconds on
the same Apple M2, Go 1.27.4 and native engine. [Raw samples](bifrost-containers.csv)
include allocations. The short and plain text cases are controls.

| Case | Prior | Container check | With borrowed tokens |
| --- | ---: | ---: | ---: |
| short | 16.01 | 16.02 | 16.75 |
| large | 429.12 | 437.24 | 440.07 |
| escape | 444.86 | 445.74 | 446.53 |
| split | 304.16 | 304.85 | 304.48 |
| json | 4277.24 | 1793.43 | 1409.98 |

The JSON case improved about 3×. Control medians were 0.1–4.6% slower
in this short run, so these results do not establish a benefit for plain
text. The JSON case still allocates a roughly 1 MiB
buffer for the two joined forms. The result describes SDK inspection on
this fixture and excludes network and model time. To repeat the profile
in `bindings/go/bifrost` with the native backend:

```sh
go test -tags streamredact_native -run '^$' -bench '^BenchmarkTextParts$/^json$' \
  -benchtime 4s -cpuprofile cpu.out -o parts.test .
go tool pprof -top parts.test cpu.out
```
