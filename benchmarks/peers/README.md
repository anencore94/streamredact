# Choosing where to scan a coding agent's tool output

For native boolean decisions with frequent matches and escape-heavy input,
see the [shared-policy field comparison](fields.md). The original native
and HTTP measurements below use different fixtures and worker counts.

A local file reader returns a build log. Can a team stop a private identifier at the tool boundary, and what will checking every ordinary log cost? This benchmark compares **field decisions**, then times only calls that pass the relevant controls. No prompts, credentials, repository excerpts or provider traffic are required.

For these fixtures, embedding the scanner kept the 64 KiB clean check under 8 µs at the median. Near matches raised that to 90 µs. If the runtime already has the whole field and only needs a boolean, include a precompiled RegexSet in the decision. A service may still be appropriate when another team needs to administer policy centrally.

The [follow-up evaluation](precision.md) measures checksum precision, renamed source, scoped signal groups and the fixed-format ID optimization. The tables below preserve the original baseline.

## What passed and what failed

- **Shared controls.** Each of StreamRedact, Rust RegexSet, Siphon and Pipelock passed 62/62 cases across 1, 32 and 128 case-insensitive rules. The fixture checks the first, middle and last configured IDs, lowercase matches, extra digits, boundaries and an unconfigured ID. It samples the rule set. Ark is only in the coverage profile.
- **Separate requests.** StreamRedact SessionGuard and [Pipelock Scan API](https://github.com/pipelab-org/pipelock/blob/v3.8.0/docs/scan-api.md) both caught 14/14 completing fragments, allowed 14/14 near misses and never denied a prefix. Each trial has a fresh session. Splits cover every internal cut, three fragments and one character per request. This does not retract previously released prefixes. To enforce zero bytes to a provider for a single blocked request, hold the entire request through the final verdict. See the [gateway tests](../../integration/test_gateway_litellm_protocols.py).
- **Coverage.** Four synthetic families contribute six positives and six near misses each. Eight benign fields complete the 56 cases. Labels call for credential shapes, example email addresses and valid test cards. Some products intentionally omit categories or use different thresholds. These counts describe the chosen policies on this small fixture.

| Coverage profile | Hits / 24 | False alarms / 32 | Observed discrepancy |
| --- | ---: | ---: | --- |
| StreamRedact example policy, both interfaces | 24 | 6 | Four regexes accept card-shaped numbers with invalid check digits. |
| [Siphon 2.12.1](https://github.com/oxide11/dlpscan-rs/tree/7122cf28052d0a6603f8a0cbcfbd0365c21fe2f3) default scan | 24 | 5 | Short GitHub-shaped strings triggered findings. |
| [Patronus Ark Core 0.1.20](https://crates.io/crates/patronus-ark-core/0.1.20) native PII and DLP | 18 | 1 | Six GitHub-shaped positives missed and one near miss flagged. |
| [Pipelock 3.8.0](https://github.com/pipelab-org/pipelock/releases/tag/v3.8.0) balanced mode with default DLP patterns | 17 | 2 | Six emails and one card missed. Two short credential-shaped fields denied. |

The scorer treats any Siphon finding, either non-safe Ark result, a StreamRedact match or an explicit HTTP denial as positive. These are **policy-level decisions**. A finding may come from a different detector than the case label. Unexpected HTTP statuses, warnings and incomplete scans invalidate the run. Case IDs for every discrepancy are in the reports.

## Native measurements

[144 rows of native results](../results/peers/native.json) on macOS arm64, eight logical CPUs, Rust 1.100.0 release, StreamRedact 0.2.0-dev.4. The table uses 32 shared rules and one worker with a 64 KiB field. Each column is the median of three trials. Time and CPU are microseconds per field.

| Input | Scanner | p50 | p95 | Fields/s | CPU | Peak RSS MiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Clean | StreamRedact | 7.58 | 7.67 | 130,482 | 7.67 | 6.16 |
| Clean | RegexSet 1.13.2 | 96.46 | 102.50 | 10,259 | 97.46 | 4.98 |
| Clean | Siphon | 990.79 | 1,039.46 | 1,003 | 996.50 | 137.16 |
| Repeated near misses | StreamRedact | 90.33 | 104.33 | 10,884 | 91.84 | 6.11 |
| Repeated near misses | RegexSet | 132.54 | 140.54 | 7,460 | 134.03 | 4.98 |
| Repeated near misses | Siphon | 3,340.96 | 3,466.67 | 298 | 3,357.15 | 137.70 |

The median advantage over RegexSet falls from 12.7× to 1.47× on near misses. StreamRedact also uses more peak memory than RegexSet here. All rules share a literal prefix. Clean text has no candidates, the late hit ends on the final byte, and the dense negative repeats a one-character mismatch. Do not extrapolate these results to unrelated regexes, proximity matching, code similarity or production distributions.

The Rust harness launches a fresh process per engine and trial. Each worker warms its own scanner three times. Workers read the same hot buffer. Timings include scan creation and finalization, exclude setup and input transfer, and use one Rayon thread per process. StreamRedact returns a first hit, RegexSet checks existence, and the Siphon API constructs findings with the LAB category selected. Category filtering can still involve other engine work. The separate coverage rows exercise different rule inventories. Process high-water RSS includes setup. CPU measures process user and system time during the batch.

## Loopback HTTP measurements

[12 rows of HTTP results](../results/peers/http.json) on the same machine with CPython 3.12.11 and the installed 0.2.0.dev6 extension. Each client reuses one HTTP/1.1 connection and submits prepared JSON to the same scan endpoint with a temporary bearer token. Only stateless clean inputs with 32 custom rules are timed. Each client warms up first.

| Input | Clients | Server | p50 ms | p95 ms | Requests/s | Server CPU ms/request | RSS after batch MiB |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 64 KiB | 1 | Python fixture with StreamRedact | 0.145 | 0.180 | 6,684 | 0.113 | 32.47 |
| 64 KiB | 1 | Pipelock | 8.817 | 9.905 | 112 | 11.014 | 120.91 |
| 1 MiB | 8 | Python fixture with StreamRedact | 7.179 | 11.512 | 993 | 1.339 | 48.80 |
| 1 MiB | 8 | Pipelock | 246.696 | 291.724 | 31 | 222.615 | 373.77 |

The Python fixture only handles the test input and returns a minimal verdict. Pipelock runs its service stack. The configured text limit permits 1 MiB and the local burst allowance covers all trials. These times include request transfer, server work and response parsing. They cannot isolate engine performance or predict LiteLLM latency. Server RSS is sampled after each batch and includes retained allocations from prior batches. CPU precision depends on the OS.

Full trials use 1 KiB, 64 KiB and 1 MiB with one and eight workers. The native custom profiles process 1,024, 256 and 64 fields per repeat, respectively. Coverage processes 32 fields per repeat. HTTP processes 512, 128 and 32. Small samples make p99 noisy. Repeat on an idle target host before setting a budget.

## Reproduce from the repository root

Use a fresh Python 3.12 virtual environment and current stable Rust. The download helper pins SHA-256 for macOS arm64 and Linux x86-64. The [independent Cargo workspace](Cargo.toml) pins Siphon to its repository revision. None of these comparison dependencies ship in the library.

```sh
python -m pip install --config-settings=maturin.build-args=--locked ./bindings/python -r benchmarks/requirements.txt
cargo build --release --locked --manifest-path benchmarks/peers/Cargo.toml
sh benchmarks/peers/fetch-pipelock.sh
python -E -s benchmarks/peers/test_peers.py -v
python -E -s benchmarks/peers/run.py > dist/comparison/native.json
python -E -s benchmarks/peers/scan_api.py --pipelock dist/comparison/pipelock > dist/comparison/http.json
python -E -s benchmarks/peers/check.py dist/comparison/native.json dist/comparison/http.json
```

Add `--smoke` to **both** measurement commands for short 1 KiB trials. [CI](../../.github/workflows/peer-comparison.yml) runs those controls on relevant changes and accepts a manual full run. The check rejects different fixture hashes, new StreamRedact coverage errors, early denials, missed custom controls and incomplete grids. Timing has no pass threshold on shared runners. The [generator](corpus.py) and the JSON reports contain synthetic inputs or aggregate metrics and case identifiers. Keep private trace replays outside the repository.
