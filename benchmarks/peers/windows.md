# Streaming decisions on large reads

A gateway that receives a large decoded field can pass it to
`scan.push(bytes)` without first breaking it into small chunks. The Rust
scanner now inspects complete 16 KiB windows directly in the caller's
slice. It stages the unfinished tail before returning. A partial earlier
read still gets its context and overlap. Call `finish()` before allowing
a request and withhold all provider bytes until approval.

In an initial trial, borrowing windows helped clean fields but made a
one-rule log full of near misses slower. The fixed-layout identifier
matcher now handles a single eligible rule too. After eight nearby
delimiter misses it screens for the delimiter and the last digit together.
Every candidate still goes through the full identifier and boundary checks.
The [reference tests](../../tests/precision.rs) cover punctuation, repeated
names, digit lengths and split positions.

## Measurements

The [paired harness](paired_fields.py) replays the same [60 workloads](fields.md)
on the baseline and candidate. Five alternating trials per pair, each with
8,192 decisions for 1 KiB or frequent matches and 512 otherwise. Each
process compiles and warms a scanner per worker. The results below use
the median of each trial metric, on Apple M2, macOS arm64, Rust 1.100.0.
Each build passed 92 labeled controls and checked every timed verdict.
All inputs are synthetic. This measures boolean decisions on decoded
fields supplied in a single push. Frequent matches allow early termination.

| Baseline | Size | Lower / equal / higher p50 | Lower / equal / higher p99 | Median throughput ratio |
| --- | --- | ---: | ---: | ---: |
| [v0.3.0](../results/peers/windows-v030.csv) | 1 KiB | 12 / 16 / 2 | 13 / 11 / 6 | 1.02× |
| v0.3.0 | 1 MiB | 30 / 0 / 0 | 30 / 0 / 0 | 2.32× |
| [007b254](../results/peers/windows-before.csv) | 1 KiB | 12 / 18 / 0 | 14 / 6 / 10 | 1.03× |
| 007b254 | 1 MiB | 30 / 0 / 0 | 30 / 0 / 0 | 2.34× |

With 32 rules and one worker, the 1 MiB near-miss p50 fell from 160.25
to 38.42 µs relative to v0.3.0. Clean p50 fell from 29.29 to 12.58 µs.
Across the 30 large cases median CPU time per decision fell by 57%
using the median of candidate-to-baseline ratios. Peak RSS was similar.

For 1 KiB, the 32-rule single-worker late and escaped hits rose from
84 to 125 ns against v0.3.0. This is one observed timer step. CPU time
per decision rose by 3 and 5 ns respectively. The two p50 differences
did not appear against 007b254. Small-request tail latency varied in both
comparisons. Do not assume a speedup for every input, CPU or host.

## Reproduce

Keep separate copies of the comparison binary built at each revision.
From the root of each checkout, build with:

```sh
cargo build --locked --release --manifest-path benchmarks/peers/Cargo.toml
```

Then run from the candidate checkout, pointing `baseline` at either
baseline checkout. Use the default Cargo target directory or adjust both
binary paths.

```sh
baseline=../streamredact-v0.3.0
bin=benchmarks/peers/target/release/streamredact-comparison
python -Es benchmarks/peers/paired_fields.py "$baseline/$bin" "$bin" > paired.csv
python -Es benchmarks/peers/test_peers.py -v
cargo test --release --locked -p streamredact
```
