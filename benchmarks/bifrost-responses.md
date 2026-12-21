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
