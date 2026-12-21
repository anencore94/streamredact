# Native decisions on gateway text fields

A gateway has one decoded field and needs to decide whether to forward
the request. Compare the streaming Rust API, Siphon and Rust RegexSet
with the same case-insensitive rules and synthetic ASCII input. All three
produce a boolean in the [harness](src/main.rs). The amount of work differs.
RegexSet can stop at the first hit. StreamRedact returns a rule and span
after resolving pending matches. Siphon builds findings and the harness
checks whether the list is empty.

## Building fixed-layout ID policies

For a policy made entirely of compatible ID patterns, the compiler now
selects the ID matcher before allocating individual regex engines. It
still checks each pattern's syntax, assertions and width. Mixed layouts,
proximity rules and checksum policies retain their previous path.

The [paired run](../results/peers/ids-before.csv) alternated the previous
build (813b755) and this change for five trials per condition on an M2.
For each of the 60 conditions, take the median of five process peak RSS
values. The table averages those medians over 20 conditions per rule count.

| Rules | Previous MiB | New MiB | Conditions with lower peak RSS |
| ---: | ---: | ---: | ---: |
| 1 | 5.451 | 4.466 | 20/20 |
| 32 | 8.512 | 4.845 | 20/20 |
| 128 | 16.541 | 5.367 | 20/20 |

Peak RSS includes startup, the input and workers. It does not measure
the size of a live policy alone. Timed scans exclude policy compilation.
Across conditions the median paired throughput ratio was 1.001×.
The p99 fell in 25 conditions, tied in 23 and rose in 12. To repeat,
use the [paired procedure](windows.md#reproduce) with 813b755 as the
baseline and the three-engine procedure [below](#reproduce).

In the [new three-engine run](../results/peers/fields-ids.jsonl), all
engines passed 92 controls each. StreamRedact used less peak RSS in
60/60 conditions against each peer. Its median latency was lower in
60/60 against Siphon and 58/60 against RegexSet, with two ties.
RegexSet had higher throughput in five conditions and lower p99 in
six. All six p99 losses were on 1 KiB fields. These results cover
boolean decisions on synthetic IDs, including workloads where the
first match lets the scanner stop early.

```sh
python -Es benchmarks/peers/field_report.py --markdown < benchmarks/results/peers/fields-ids.jsonl
```

## After borrowing Rust scan windows

The [second run](../results/peers/fields-optimized.jsonl) uses the same
60 conditions and pinned engines with the [optimized scanner](windows.md)
at `82d11d4`. All three engines passed the 46 positive and 46 negative
controls. The M2 results below count how often StreamRedact's median
decision latency was lower, equal or higher. Every condition has one vote.

| Peer | Size | p50 lower / equal / higher | p99 lower / equal / higher |
| --- | --- | ---: | ---: |
| Siphon | 1 KiB | 30 / 0 / 0 | 30 / 0 / 0 |
| Siphon | 1 MiB | 30 / 0 / 0 | 30 / 0 / 0 |
| RegexSet | 1 KiB | 28 / 2 / 0 | 23 / 1 / 6 |
| RegexSet | 1 MiB | 30 / 0 / 0 | 30 / 0 / 0 |

The two p50 ties were frequent matches on short fields. RegexSet used less
peak process memory in all 60 cases and had higher throughput in two.
For short fields, small timing differences can be one clock tick. The
comparison covers fixed-layout synthetic IDs, which StreamRedact can
specialize. Other expressions, rewriting every match and full gateway
requests need separate measurements.

Recompute the counts from the raw trials with:

```sh
python -Es benchmarks/peers/field_report.py --markdown < benchmarks/results/peers/fields-optimized.jsonl
```

Lower is preferable for latency, CPU and peak RSS. Higher is preferable
for operations per second. The report only compares complete runs with
matching field digests and passing controls. Use the [paired runs](windows.md)
to isolate the Rust change. The two peer runs were collected separately.

## Earlier M2 baseline

[All 540 measurements and controls](../results/peers/fields.jsonl)
used checkout `007b254` on macOS arm64, Rust 1.100.0, Siphon 2.12.1
(`7122cf2`) and regex 1.13.2. Each engine passed 46 positive and 46 negative
controls across the policies with zero misses and zero false alarms. The
labels cover this synthetic corpus only.

Across 60 combinations, StreamRedact had lower median latency than Siphon
in 60 and RegexSet in 50. For p99 the counts were 60 and 47. RegexSet
used less peak RSS throughout. The closest latency contest was early
denial on frequent matches, where StreamRedact had a lower median than
RegexSet in only six of twelve combinations. These local trials ran on a
shared development machine. Small differences need independent replication.

Here are selected 1 MiB results with 32 rules and one worker. Time and
CPU are microseconds per decision.

| Workload | Engine | p50 | p95 | p99 | CPU | Peak RSS MiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| clean | stream | 29.541 | 32.334 | 34.75 | 30.414 | 7.781 |
| clean | regex_set | 1544.916 | 1638.292 | 1690.083 | 1556.555 | 6.656 |
| clean | siphon | 15817.75 | 16366.917 | 17153.667 | 15887.266 | 139.828 |
| near | stream | 157.792 | 169.334 | 186.625 | 158.883 | 7.828 |
| near | regex_set | 2137.083 | 2205.333 | 2238.375 | 2146.195 | 6.719 |
| near | siphon | 53122.166 | 56615.625 | 58577.833 | 53547.812 | 148.172 |
| frequent | stream | 0.333 | 0.584 | 0.667 | 0.453 | 7.781 |
| frequent | regex_set | 0.417 | 0.584 | 0.667 | 0.57 | 6.703 |
| frequent | siphon | 34095.0 | 35235.917 | 37334.958 | 34260.016 | 146.844 |

For the later Rust optimization, see [paired runs against v0.3.0 and this checkout](windows.md).

## Reading the results

Each of 1, 32 and 128 rules matches one fixed prefix followed by six
digits with word boundaries. Fields are 1 KiB or 1 MiB. Each worker
compiles a private policy and warms up three times before timing starts.
The Rust process checks every decision. The caller submits a complete
field in one push to StreamRedact. No network, JSON decoding, rewriting,
provider dispatch or inference is timed.

| Workload | Field contents | Expected |
| --- | --- | --- |
| clean | Public build log | Allow |
| near | Repeated five-digit lookalikes | Allow |
| late | One configured ID ending at the final byte | Deny |
| escaped | Literal backslashes, escaped quotes and one ID at the end | Deny |
| frequent | One distinct ID in every 256 bytes, first near byte 242 | Deny |

A frequent-match **decision** can finish without reading the full field.
Do not convert these rates into redaction throughput or use them to
predict a masker that has to replace all 4,096 IDs.

A trial measures 4,096 small or 128 large fields across one or four workers.
The runner rotates engine order and reports the median of three trials.
Each trial uses nearest-rank percentiles across workers. With 128 samples,
p99 is the second slowest observation. Treat it as a diagnostic. Process
CPU includes all workers, while peak RSS includes setup. For very early
hits, clock resolution and worker wakeup can dominate. Repeat on an idle
deployment host before setting a budget.

## Reproduce

From the repository root with Python 3.12 and Rust installed:

```sh
cargo build --locked --release --manifest-path benchmarks/peers/Cargo.toml
mkdir -p dist/comparison
python -Es benchmarks/peers/fields.py > dist/comparison/fields.jsonl
python -Es benchmarks/peers/field_report.py < dist/comparison/fields.jsonl > dist/comparison/fields.csv
python -Es benchmarks/peers/test_peers.py -v
```

For a wiring check, add `--smoke` to the generator. It runs one rule,
all five workloads, two worker counts and only the small timing fixtures.
It still checks large field labels. Keep `CARGO_TARGET_DIR` consistent
between build and measurement if overriding the default build directory.
