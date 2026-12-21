# MCP gateway measurements

Apple M2, macOS arm64, Python 3.12.11, native release build, Go 1.27.4.
Synthetic local observations. Use the [integration instructions](../../docs/mcp-gateway.md)
to build from the checkout first.

```sh
python -m pip install 'cpex-pii-filter==0.3.12'
python benchmarks/mcp/run.py
(cd bindings/go && go test -tags streamredact_native -run '^$' -bench BenchmarkRelay -benchtime=5x ./mcprelay)
```

## Decoded hooks and raw JSON

[Runner](run.py) · [26 measured rows](apple-m2.csv)

One text block contains one synthetic address per KiB or a near miss with
a space in place of @. Each row runs in a new process. One untimed validation
pass checks the SHA-256 of the entire expected output, then five measured
calls give median elapsed, first output and process CPU milliseconds. All 13
positive and 13 negative fixtures matched exactly. Mismatch columns count
incorrect fixture outputs. These fixtures do not estimate real-world recall.

| Text | CPEX email only | StreamRedact hook | Raw JSON transform | First raw write |
| --- | ---: | ---: | ---: | ---: |
| 1 KiB | 0.0162 ms | 0.0163 ms | 0.0042 ms | 0.0037 ms |
| 64 KiB | 0.0248 ms | 0.0791 ms | 0.0341 ms | 0.0076 ms |
| 1 MiB | 0.2790 ms | 0.7076 ms | 0.4854 ms | 0.0077 ms |
| 10 MiB | 2.3999 ms | 7.2281 ms | 4.9995 ms | 0.0086 ms |
| 100 MiB | outside comparison | outside comparison | 51.8841 ms | 0.0196 ms |

The table shows positives. At 1 MiB the CPEX email detector was faster on
matches. On near misses the hook took 0.6280 ms versus 1.3585 ms for CPEX.
CPEX uses its email detector with ten other detectors disabled. StreamRedact
uses a narrow synthetic pattern and checks the result again. The two policies
have different coverage. Hook timings start with decoded payloads and end
when the plugin returns. No gateway, dispatch, network or serialization is timed.

The wire row reads an in-memory JSON-RPC envelope and writes to a counting
sink that discards timed output. The first write can be a JSON prefix.
Peak RSS includes Python, imported plugins, fixture construction and input.
It is unsuitable for estimating incremental engine memory. The 100 MiB row
exercises only the transformer beyond the PII plugin's default 10 MiB text
limit and the relay's 16 MiB document limit.

## Original native relay

[Loopback benchmark](../../bindings/go/mcprelay/relay_test.go) ·
[Initial run](relay-before.txt) · [Final run](relay.txt)

Each operation calls the Go handler in process with a safe request, dispatches
to a loopback HTTP server, masks two fields, validates the reply and writes to
a response recorder. Text padding indicates workload size. The first client
write waits for the full decision. Numbers below are five-operation means.
Allocation totals include the test harness and server. They measure cumulative
Go allocations per operation, excluding native allocations and peak RSS.

| Padding | JSON | SSE | JSON allocated | SSE allocated |
| --- | ---: | ---: | ---: | ---: |
| 1 KiB | 0.51 ms | 0.30 ms | 0.088 MB | 0.081 MB |
| 64 KiB | 0.77 ms | 0.90 ms | 0.69 MB | 0.90 MB |
| 1 MiB | 5.51 ms | 6.89 ms | 9.71 MB | 12.73 MB |
| 10 MiB | 37.19 ms | 62.11 ms | 88.67 MB | 109.24 MB |

The initial version decoded full SSE results twice and grew buffers dynamically.
The first revision checks the event method before decoding the terminal result,
preallocates output and uses known JSON content lengths. For 10 MiB SSE the
initial run used 186.83 MB per operation and 79.08 ms. Small JSON cases were
slower on the second run. Five iterations cannot establish timing significance.

## Session-capable relay

[Before and after](session-relay.csv) · [Concurrent runs](session-load.txt) ·
[Tests](../../bindings/go/mcprelay/session_test.go)

The following comparison supersedes the five-operation sample above. The same
stateless benchmark ran at 81ca03f and with the session-capable handler in
default mode on the same Apple M2, Go 1.27.4 and native archive. Each cell is
the median of three ten-operation means. Run the following in bindings/go.

```sh
go test -tags streamredact_native -run '^$' -bench BenchmarkRelay -benchtime=10x -count=3 ./mcprelay
go test -tags streamredact_native -count=10 -run TestConcurrentSessions -v ./mcprelay
```

| Padding | JSON before → after (ms) | SSE before → after (ms) |
| --- | ---: | ---: |
| 1 KiB | 0.236 → 0.153 | 0.191 → 0.141 |
| 64 KiB | 0.542 → 0.294 | 0.681 → 0.293 |
| 1 MiB | 4.234 → 2.348 | 6.546 → 2.669 |
| 10 MiB | 41.279 → 15.544 | 62.001 → 17.973 |

The relay validates envelope fields while inspecting tokens, feeds JSON
directly from HTTP into the redactor and compacts SSE lines in one event
buffer. It still retains a complete approved reply before writing any bytes.
At 10 MiB cumulative Go allocations per operation fell from 88.65 to 44.15 MB
for JSON and 109.22 to 54.67 MB for SSE. Small timings include scheduling noise.
No RSS, long-duration or cross-machine guarantee follows from this run.

The separate load test used eight concurrent sessions with 100 sequential
calls each, repeated ten times. Four upstream sessions returned JSON and four
returned SSE. Each run checked 640 allowed results for session identity and
two replacements, plus 160 rejected requests. Across 8,000 attempts, exactly
6,400 reached the loopback tool. The medians of the ten runs' p50, p95 and p99
were 0.164, 0.482 and 0.652 ms. These include fast local denials, use small
synthetic payloads and exclude session setup. The front end uses an in-process
HTTP recorder. The upstream uses real TCP. The standalone SDK and ContextForge
smoke tests measure correctness separately.

## Decoded hook comparison

[0.3.0](hooks-0.3.0.csv) · [checkout](hooks-checkout.csv) · [script](hooks.py)

Run `python -I benchmarks/mcp/hooks.py` with CPEX 0.1.4 in separate
environments for the Apple Silicon 0.3.0 wheel and a release build of
the checkout. Apple M2, Python 3.12, one decoded text block. Each case
warms five calls then times 100. CPU microseconds include correctness
assertions. Wall time measures the call and result extraction only. CPython
re.sub is a field-only reference that omits the plugin contract and residual
validation. The fixture holds the pattern and expected output constant.

At 1 MiB with no matches, median hook time fell from 314.67 to 56.71 µs
by avoiding an unnecessary transformed string. With 32 matches per KiB,
the hook took 2412.96 µs and the CPython reference took 2350.92 µs.
One run does not establish a ranking. Some small-input tail latencies
increased. The fixture does not measure network latency or peak memory.

## Fixed-width marker replacement

[Baseline](markers-before.csv) · [Candidate](markers-after.csv) · [Workload](hooks.py)

The original marker writer repeated a regex search from one byte past
each hit. For eligible fixed-width rules the writer now verifies candidate
positions in batches using the same column tables as deletion. This keeps
overlapping matches in one group and writes separate markers for adjacent
matches. Variable-width rules retain their original matcher.

The baseline uses the db69d32 wheel with the same hook and Rust marker
writer as 3e2679d. Both runs used the same Apple M2, CPython 3.12 and
CPEX 0.1.4 environment and the decoded hook procedure above.
One 1 MiB text block with 32 matches per KiB contains 32,768 replacements.

| Hits per KiB | Baseline p50 µs | Candidate p50 µs | Baseline p99 µs | Candidate p99 µs |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 52.67 | 56.12 | 74.04 | 71.04 |
| 1 | 362.38 | 241.60 | 414.50 | 284.08 |
| 32 | 2245.60 | 472.48 | 2446.83 | 611.71 |

The dense case improved 4.75× at the median. The clean case skips marker
replacement and measured 6.6% slower. The 256-byte control also increased
from 5.17 to 5.38 µs. The CPython control is case-sensitive and uses only
uppercase fixtures. Treat it as a timing reference for these bytes. It does
not implement the hook's complete policy.

## Bounded decimal identifiers

[Before](decimal-before.csv) · [After and CPython](decimal-after.csv) · [Script](decimal.py)

Run `python -I benchmarks/mcp/decimal.py --native-only` with a release
wheel built at 405edbc. Install the candidate wheel and repeat without
`--native-only`. This measures one decoded plain-text field in the MCP
adapter. It excludes network, JSON parsing of the envelope and tool dispatch.

Each 256-byte unit contains zero, one or eight identifiers, plus near misses
for length, boundaries and unconfigured prefixes. One or sixteen prefixes
accept 4–8 digits. Both implementations use ASCII case folding, check for
a hit before masking, insert the same marker and check the transformed field
for residual matches. The script checks each output against independently
assembled text. Its nonoverlapping identifiers avoid differences between
overlap semantics. The Python reference covers only this plain-text policy.

Each row runs in a fresh process on Apple M2, CPython 3.12.11. After five
warmups, 100 calls provide wall-time percentiles and mean process CPU time.
Peak RSS includes the interpreter, imports, policy, input and expected text.
One run per row does not establish a reliable ranking for small differences.

| 1 MiB, 32 matches per KiB | Before p50 µs | After p50 µs | After p99 µs | Python re p50 µs |
| --- | ---: | ---: | ---: | ---: |
| 1 rule | 3305.29 | 1151.96 | 1327.79 | 13408.46 |
| 16 rules | 4476.94 | 1516.02 | 1626.50 | 17514.69 |

Reusing the literal and decimal matcher reduced median time in 11 of 18
cases. All eight 64 KiB and 1 MiB cases with matches improved. Five clean
cases and two 256-byte single-hit cases were slower. The candidate beat
Python re in 15 of 18 rows and lost three 256-byte cases. In the dense
16-rule 1 MiB case it used 32,688 KiB peak RSS versus 24,672 KiB for re.

### When the first token is masked

[Leading-marker run](decimal-marker.csv) · [Previous run](decimal-after.csv)

A cProfile trace of 10,000 single-hit fields showed 10,000 JSON decoder
calls. Each transformed field started with the literal `[REDACTED]`, which
cannot begin a valid JSON document. The adapter checks these bytes directly
for residual matches. An actual JSON array still receives decoded validation.

Repeat the same decimal script with the leading-marker change. The 256-byte
single-rule single-hit median fell from 4.50 to 1.50 µs. Its p99 was 7.38 µs
versus 3.42 µs for Python re. The new median was lower than re in all 18
rows and lower than the preceding native run in 16. Both nonzero 64 KiB
16-rule cases were slower than before. Every positive fixture starts with
a match. Results for other token positions may differ. The change does
not affect clean fields, so movement on those rows reflects run variation.

## Concurrent decoded result hooks

[Workload](hook_load.py) · [Python re and previous hook](load-before.csv) ·
[Optimized hook](load-after.csv) · [Parity tests](../../integration/optional/test_interceptors.py)

Run `python -I benchmarks/mcp/hook_load.py` with the checkout wheel from
`67fe33a`, then repeat with `--native-only` and the candidate wheel.
Apple M2, CPython 3.12.11, CPEX 0.1.4, Rust release builds. The reference
replaces string matching with CPython's ASCII case-insensitive `re` inside
the same CPEX post-hook traversal. Both use `DEMO-[0-9]{6}`, the same
marker, residual checks and concatenation policy. Results are for this
synthetic policy and exclude gateway dispatch, transport and serialization.

Each row uses a fresh process, 1 or 4 worker threads sharing one plugin,
5 warmups per worker and 100 measured calls total. Times are per-call
microseconds. CPU is total worker thread CPU per call. Throughput and CPU
include output checks. Peak RSS covers the entire process including imports
and fixtures. Tiny requests can run serially within a Python timeslice even
with four workers. These are closed-loop tests with no queueing model.

| Bytes | Workers | Fixture | re p50 µs | Previous p50 µs | Candidate p50 µs | Candidate p99 µs |
|---:|---:|---|---:|---:|---:|---:|
| 256 | 4 | dense | 10.67 | 73.33 | 5.12 | 9.00 |
| 1048576 | 1 | clean | 3810.69 | 51.33 | 34.35 | 38.92 |
| 1048576 | 1 | sparse | 8597.83 | 216.04 | 183.90 | 259.42 |
| 1048576 | 4 | dense | 31455.29 | 581.54 | 578.83 | 1795.67 |
| 1048576 | 4 | split | 30719.21 | 577.27 | 345.71 | 398.17 |
| 1048576 | 4 | escaped | 47215.23 | 3668.38 | 3500.31 | 3642.17 |

The scanner borrows complete fields and combines replacement and finalization
in one native call. Fields up to 256 bytes avoid a GIL release and reacquire.
All 20 medians fell in this run. Two p99s rose, including four-worker dense
1 MiB from 1111.88 to 1795.67 µs. A single run of 100 calls is a noisy tail
estimate. Inspect the CSV for CPU, throughput and memory tradeoffs.

Sparse and dense place 1 and 32 hits per KiB (1 and 20 at 256 bytes).
Clean, sparse and dense end in a near miss. Split and escaped require
denial for a token spanning two text blocks or hidden in a JSON escape.
All 6,000 measured verdicts and outputs matched the fixtures, including
unchanged near misses and no released denied results. This checks emitted
results after execution. Request-side zero-byte checks are separate.

## Embedded JSON in tool fields

Use the [same runner](hook_load.py) with `--embedded` in the CPEX 0.1.4 environment above. Run it once with the wheel at `b856c18` and once with the candidate. Add `--native-only` to skip the Python reference on repeat runs. The expanded workload keeps the five controls and adds nested text with a near miss, escaped Korean text before a match, and an array with a protected value in its last block.

A local profile of 180 one-MiB escaped denials attributed 141 of 160 ms to Python JSON decoding in the tool masking path. The candidate scans the raw spelling first and then checks individual decoded fields in Rust. Source and normalization policies retain their existing Python checks.

| 1 MiB, four workers | [Before p50 µs](embedded-before.csv) | [After p50 µs](embedded-after.csv) | [Python re p50 µs](embedded-python.csv) | After p99 µs |
| --- | ---: | ---: | ---: | ---: |
| Escaped match | 3,475 | 133 | 45,601 | 272 |
| Nested near miss | 3,490 | 133 | 46,928 | 176 |
| Escaped Korean | 4,098 | 585 | 62,308 | 773 |
| Array | 3,559 | 135 | 45,960 | 198 |

Across the 32 conditions, the candidate had higher measured throughput than both the prior wheel and the Python reference in this run. All three passed every output and denial check. Single-worker p99 rose in three controls, from 5.46 to 5.96 µs on clean 256 B, 256 to 264 µs on sparse 1 MiB, and 461 to 464 µs on dense 1 MiB. With only 100 calls per row these tail estimates are noisy. This measures CPEX post-invoke processing on synthetic inputs. A separate [live ContextForge test](../../integration/optional/test_contextforge_live.py) verifies zero new target connections and zero requests on denial, including a late escaped identifier after 64 KiB. Its near miss reaches the target once and the return value is masked.

## Borrowed MCP fields

The post-invoke hook already has each complete string. It now borrows the
UTF-8 input for `Policy::replace_field` and decodes directly into the Python
result. The streaming and complete-field APIs share the marker writer.
The hook still rejects broken UTF-8 and checks the transformed text for
residual matches before release.

On an Apple M2 with CPython 3.12.11 and CPEX 0.1.4, we ran the same
[hook workload](hook_load.py) against release wheels built from
`e1f75fb` and this checkout. The [baseline](field-masks-before.csv) and
[candidate](field-masks-after.csv) each used 2,000 calls per condition.
These 1 MiB fields contain one or 32 IDs per KiB, starting at byte zero.

| IDs per KiB | Threads | p50 µs before → after | p99 µs before → after | Calls/s before → after |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 1 | 168.54 → 132.75 | 212.29 → 160.88 | 5,003 → 6,206 |
| 1 | 4 | 446.79 → 382.08 | 578.62 → 533.00 | 8,411 → 9,615 |
| 32 | 1 | 414.98 → 368.04 | 521.88 → 426.67 | 2,207 → 2,520 |
| 32 | 4 | 445.58 → 437.50 | 789.54 → 658.88 | 8,065 → 8,340 |

The 256 B cases also gained throughput. Single-thread dense p99 rose from
4.58 to 5.38 µs. A [discarded variant](field-masks-fused.csv) checked
replacement bytes before returning to Python. With four threads and one ID
per KiB, it reached 10,779 calls/s but p99 climbed to 1,460 µs. We kept
the separate residual check for lower tail latency.

A second 2,000-call sweep added clean text, split blocks and embedded
JSON controls. Across the [32 baseline](field-before.csv) and
[32 candidate](field-after.csv) cases, all eight mask cases improved
throughput and p99. Eight controls had lower throughput, with the largest
drop on single-thread escaped 1 MiB text (10,268 to 9,768 calls/s).
The four-thread clean baseline had an unusually high p99 of 2,310 µs.
These controls skip replacement, so their variation is a reason to repeat
the measurements on the deployment host. Every call checked either the
expected denial or exact output. Each worker also checked its input after
the run.

The [Python re comparison](field-re.csv) used 100 calls per condition
in the same CPEX traversal. The native hook had higher throughput in all
eight cases. For single-thread dense 256 B, Python re had lower p99
(13.96 vs 20.92 µs). These measurements exclude network and tool execution.
The short runs have only one observation above the reported p99.

[Peak traced Python allocations](mask_memory.py) on dense ASCII dropped
from [2,031,690 bytes](field-memory-before.csv) to
[1,015,849 bytes](field-memory-after.csv). The warmed Unicode cases saved
less. This measurement excludes native allocations and input construction.
The hook CSVs include process peak RSS, thread CPU per call and p95.

Run these commands with the candidate scripts and each installed wheel.
Use the last command on the candidate to include the Python reference.

```sh
python -I benchmarks/mcp/hook_load.py --masks-only --native-only --samples 2000
python -I benchmarks/mcp/hook_load.py --embedded --native-only --samples 2000
python -I benchmarks/mcp/mask_memory.py
python -I benchmarks/mcp/hook_load.py --masks-only
```
