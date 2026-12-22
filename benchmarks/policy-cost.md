# What does one gateway inspection cost?

Use [the runner](policy_cost.py) to budget CPU for a single complete Chat request
on your own hardware. Install a release wheel with the gateway extra in a clean
environment and run from the repository root on Linux or macOS.

```sh
python -I benchmarks/policy_cost.py --samples 1000 > costs.csv
```

The script starts a fresh Python interpreter per row, loads a reviewed synthetic
policy once and checks the expected decision on every iteration. Each row has
20 warmups followed by 1,000 sequential checks by default. Select a subset with
`--policies secrets pii-global`. Inputs are exactly 1 KiB, 64 KiB and 1 MiB.
A near miss or a match ends the single user message. Different fixtures exercise
different rules so the rows cannot isolate the cost of adding one more rule.

This path includes UTF-8 and strict JSON decoding, model envelope validation,
field traversal and scanning. It excludes policy compilation, uploads, HTTP,
telemetry, response work and network queues. The standalone Chat gateway needs
structured validation. Its costs do not predict byte-only filtering throughput.

- `cpu_us` is mean process CPU time per decision including loop bookkeeping.
  Multiply by sustained requests per second and divide by one million for
  approximate busy CPU cores spent on this step. Allow for other work and bursts.
- `p50_us`, `p95_us` and `p99_us` are nearest-rank wall times in microseconds.
  No concurrent users or scheduler isolation. Do not use these as service SLOs.
- `peak_mib` is the OS high-water RSS of the entire child process including
  Python startup, imports, compilation, fixture construction and measurement
  storage. It is neither per-request allocation nor memory added by a rule.

## Example run

[Raw measurements](policy-cost-m2.csv) from an Apple M2 on macOS 27.2.1,
CPython 3.12.11 and a release wheel built from the source at
`e3d1c265d22c` with Rust 1.100.0. The wheel still carried the development
checkout's 0.3.0 metadata. The published 0.3.0 wheel lacks the two new packs.
The table shows 1 MiB requests. The single regex is `internal-[0-9]{5}`.

| Policy | Allow CPU µs | Deny CPU µs | Allow p99 µs | Deny p99 µs | Higher peak MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| one-regex | 946 | 949 | 1359 | 1266 | 34.23 |
| secrets | 1020 | 997 | 1386 | 1192 | 34.86 |
| pii-kr | 977 | 991 | 1407 | 1409 | 34.55 |
| pii-global | 1798 | 1712 | 3279 | 2397 | 34.14 |
| finance | 1662 | 1733 | 2209 | 2858 | 34.78 |
