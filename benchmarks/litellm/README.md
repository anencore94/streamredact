# LiteLLM integration and recurring benchmarks

An agent sends free text, calls a file tool or sends the result back to a model. These experiments exercise an installed StreamRedact package, a real LiteLLM gateway and a loopback HTTP provider. Each clean control must reach the provider exactly once. For a policy denial or unsupported input, the provider's connection, body byte and request counters must all stay unchanged. The wire tests run each fixture with ordinary and streamed responses, including an escaped identifier in a tool argument and a 1 MiB result with the identifier at the end.

| Deployment | Package | Paired comparison |
| --- | --- | --- |
| Python Chat proxy | Public 0.3.0 and checkout, separate jobs | Same Python proxy with and without the pre-call hook. Both installs use agent mode for tool calls and results. |
| Supervised Chat proxy | Public 0.3.0 and checkout, separate jobs | Same supervisor with and without the hook. Each Chat wire test checks the Python serving header. A separate probe uses the same clean Messages request and configures only the guardrail differently. The baseline must be served by Rust, the guarded probe by Python with a settings reason. The Chat-only hook rejects this Messages probe before provider dispatch. |
| Front proxy before supervised Chat and Responses | Checkout | Direct to the supervisor versus the StreamRedact CLI in front of the same configuration. Direct control requests identify the upstream's Python route. The front proxy limits the response headers exposed to clients. |
| Front proxy before standalone Rust Messages | Checkout | Rust gateway binary alone versus the StreamRedact CLI in front of the binary. Only the standalone gateway has the mock provider URL. It has no Python companion. The scanner in this deployment lives in the front proxy. |

The pinned LiteLLM and litellm-proxy version is **1.115.0.dev1**. It includes a Rust gateway binary for the Ubuntu runner and a supervisor exposing route decisions. The experiment installs a2a-sdk 1.1.0 because this proxy imports its card resolver at startup. All provider credentials and payloads are synthetic.

## When it runs

The [GitHub Actions workflow](../../.github/workflows/litellm-routes.yml) runs smoke checks on relevant pull requests and pushes to main. Its full benchmark runs every Monday at **03:17 UTC**. From the Actions tab choose **LiteLLM routes and performance → Run workflow → full** to repeat it. Each job writes a summary, raw JSON samples and its installed Python package list. Artifacts are retained for 90 days.

## Reading the results

- **HTTP.** The full profile uses 1 KiB, 64 KiB and 1 MiB decoded fields at concurrency 1 and 8. The front CLI runs with 32 in-flight slots. At the product default of eight slots, eight closed-loop clients reached admission capacity on the Linux runner and received HTTP 429. The performance job treats any 429 as a failure. Each arm warms up with one request per client, then times 96 non-streaming requests per case. The seeded arm order varies by case. The client reads the whole response. Each row records p50/p95/p99, requests/s, gateway process-tree CPU ms/request, sampled maximum summed RSS, and provider counts. Baseline, guarded, clean and matching inputs are labeled independently. A denied request avoids the provider work that the unguarded baseline performs. The smoke profile uses four samples per case at 1 KiB and one client.
- **Pure hook.** In the Python jobs, a separate process calls the installed async pre-call hook on the prebuilt decoded Chat request and compares it to an async pass-through. The full run varies the field size and uses 1 or 64 regex rules, four warm-ups and 128 paired samples. This measures the callback body, including UTF-8 conversion, the PyO3 call and the Rust scan. It excludes proxy dispatch, HTTP, input construction and model inference.
- **Resource attribution.** HTTP CPU and RSS include the selected LiteLLM process, its children and the front proxy where present. The mock and benchmark driver are outside this sum. RSS is sampled at the beginning, end and every 50 ms. Shared pages can appear in multiple processes. Short runs can report zero CPU at the OS counter resolution.
- **Comparisons.** Use the same protocol, package version, route, field, decision, concurrency and profile. Clean tools must reach the provider once on both installs. The artifact records the commit, runner image, Python and package versions. Shared runner timings are informational. Route, status and provider-count changes fail the job.

## Reproduce locally

Use a separate CPython 3.12 environment per package. Install from the repository root. For the published experiment replace the last argument with `'streamredact[litellm]==0.3.0'` and set `--package published`. Front-proxy cases require the checkout.

```sh
python -m pip install --config-settings=maturin.build-args=--locked \
  'litellm[proxy]==1.115.0.dev1' 'litellm-proxy==1.115.0.dev1' \
  'a2a-sdk==1.1.0' -r benchmarks/requirements.txt './bindings/python[litellm,gateway]'
export LITELLM_LOCAL_MODEL_COST_MAP=True
python -I benchmarks/litellm/routes.py --route supervised --package checkout \
  --profile full --output dist/litellm-routes/http.json
python -I benchmarks/litellm/summary.py dist/litellm-routes/http.json
python -E -s benchmarks/litellm/hooks.py --package checkout --profile full \
  --output dist/litellm-routes/hook.json
```

The other route names are `python`, `front-chat`, `front-responses` and `front-rust`. Use `--profile smoke` for a short run. The standalone Rust test requires the executable installed next to the Python interpreter by the litellm-proxy wheel.

## Tool argument profiling

See the [0.2.0 local macOS results](../results/litellm-macos-0.2.0/README.md) and [earlier Ubuntu results](../results/litellm-tool-arguments/README.md) for separate comparisons with the original decoder.

The agent pre-call hook checks the function name, validates its arguments, then scans the original JSON text and each decoded key and value in order. A 1 MiB plain string in a function call used to spend most of its time in CPython's JSON decoder. The Python binding recognizes nested objects with up to 16 unique keys per object, arrays, strings, integers up to 18 digits, booleans and null in Rust. Unescaped spans borrow the input during parsing. Complete Unicode escapes are decoded four digits at a time. The streaming Chat parser retains incremental decoding and shares surrogate validation. Inputs exceeding 256 values, depth 32 or 16 keys per object defer to the original validator, as do floats, larger integers, duplicate decoded keys, malformed input and unpaired surrogates. Matching, normalization and code or signal policies still use the same fields.

The **Profile and compare two installed LiteLLM hooks** job builds baseline revision `de550c726c165139ff20a80eeec0aeb1324338d6` and the tested revision in separate directories on the same runner. Both use Python 3.12, LiteLLM 1.115.0.dev1 and the same dependency installation. The comparison first runs the same live provider assertions and differential field-order tests against both builds. Two timed passes alternate the build order (before/after, after/before). Both builds use the same shuffled case order in each pass. Full runs take 128 measured calls per pass after eight warm-up calls per fixture. Timing covers successful and denied pre-call hooks, including UTF-8 conversion and the Rust matcher. Pure-hook values are absolute elapsed times on prebuilt requests. The async pass-through is a separate control.

| Workload | Cases |
| --- | --- |
| Lightweight hook and request | Async pass-through, a model-name check, a 32 B message with the plain and agent hooks, and a 32 B string tool argument |
| Input size and policy | 1 KiB, 64 KiB and 1 MiB arguments, a 1 MiB message and result, and one versus 64 rules on the same large argument |
| Matching and validation | Early and late literal hits, a late escaped hit, ordinary escaped content, a newline-heavy value, nested and mixed JSON, a duplicate key, and 16 versus 17 members |
| Live HTTP | Same Python proxy with each build. 32 B and 1 MiB tool arguments, clean and late escaped hits, one and eight concurrent clients, 48 measured requests per case per full pass |

Each raw report contains the sample times, fixture digests, decisions, decoder and scan stage medians, and cProfile self-time. Stage microbenchmarks use prebuilt values and time separate operations. The HTTP rows additionally record throughput, process-tree CPU, sampled RSS and mock provider counts. Download the `tool-argument-comparison-full` artifact for the four raw reports and median comparison.

To replay the comparison locally, install the common dependencies from the workflow into one CPython 3.12 environment. Build each revision with `python -m pip install --no-deps --config-settings=maturin.build-args=--locked --target DIRECTORY /path/to/checkout/bindings/python`. Run the following command with the two installed directories.

```sh
LITELLM_LOCAL_MODEL_COST_MAP=True python -I benchmarks/litellm/argument_cost.py \
  --before dist/before --after dist/after --output dist/tool-argument-profile
```


The checkout Python job also exercises the release's unified `StreamRedactGuardrail` against a live proxy. Its [callback benchmark](unified.py) times `apply_guardrail` directly on prebuilt tool calls with one regex. The JSON string length includes its key and delimiters. The `unified.json` artifact contains per-call samples in microseconds after eight warm-ups for each size and verdict. The [HTTP tests](../../integration/test_litellm_unified.py) exercise adapter extraction, SSE output and provider receipts.

## Native tool argument checks

On macOS arm64, CPython 3.12.11 and LiteLLM 1.113.0, run
`python -E -s benchmarks/litellm/unified.py --profile full --output result.json`
with each installed release-mode checkout wheel. The baseline is a1b0674
with decoded argument checking. The candidate scans borrowed flat strings
inside Rust. Both check the function name, serialized JSON and decoded fields.
Nested objects and code-reference policies retain the Python path.

Median microseconds for 128 timed calls after eight warmups per case in
[unified.py](unified.py), one run per build on the same host. These include
LiteLLM callback accounting and exclude network time and input extraction.
Small differences may reflect run noise. See [individual timings](native-tool.csv).

| Argument bytes | Decision | Baseline µs | Native µs |
| ---: | --- | ---: | ---: |
| 32 | allow | 19.96 | 18.25 |
| 32 | block | 9.12 | 7.54 |
| 65536 | allow | 47.75 | 36.12 |
| 65536 | block | 23.85 | 18.04 |
| 1048576 | allow | 402.71 | 306.00 |
| 1048576 | block | 241.54 | 166.21 |

## Borrowed argument windows

The same callback benchmark above compares the copying tool scanner in
`9069264` with `Policy::first_match` on borrowed windows. The baseline
includes an independent request masking change, unused in these block
policy cases. The candidate is based on `fefafbd`. Both wheels use
the same flat argument parser. [Six cases](borrowed-tool.csv) report
medians and nearest-rank p95 and p99 from 128 calls per case on Apple M2.

For 1 MiB arguments, allow median went from 297.75 to 263.79 µs and
block from 166.13 to 149.31 µs. The 32-byte medians increased by less
than 0.5 µs, and 64 KiB allow p99 went from 35.71 to 62.75 µs in this
single run. [Regression tests](../../integration/test_agent.py) check
escaped and literal hits near window boundaries and rule precedence.

## Named request masking

[Before](named-before.csv) · [After](named-after.csv) · [Workload](named_mask.py)

Install a release-mode Python wheel from 7c452ff and run the candidate's
`python -I benchmarks/litellm/named_mask.py`. Repeat with the candidate
wheel in the same environment. Apple M2, CPython 3.12.11. Each row times
100 masks after five warmups. The script verifies the entire output and
the ordered list of rule names after each call. It measures a single
decoded field, excluding proxy overhead, network and provider work.

The original masker restarted a Python scanner on a sliced suffix after
each hit. The default named marker now uses one Rust call. Each restart
treats the suffix as a fresh field, including for word boundaries.
Custom templates and policies with code references still use the previous
path. The CLI report limit does not apply to either masking path.

| 1 MiB input | Hits per KiB | Before p50 µs | After p50 µs | After p99 µs |
| --- | ---: | ---: | ---: | ---: |
| 1 rule | 0 | 49.65 | 27.38 | 38.38 |
| 1 rule | 1 | 2291.08 | 321.56 | 374.75 |
| 1 rule | 32 | 58533.02 | 3164.25 | 3655.88 |
| 16 rules | 0 | 143.00 | 120.67 | 302.96 |
| 16 rules | 1 | 2232.48 | 335.44 | 1601.88 |
| 16 rules | 32 | 58881.56 | 2843.85 | 3155.25 |

All 18 medians decreased in this run. For 16 rules the 1 MiB clean p99
increased from 162.75 to 302.96 µs. These synthetic fields repeat a
1 KiB block with matches for the last rule clustered at its start.
This does not establish the same gain on other rule distributions.
The [live proxy test](../../integration/optional/test_dense_masking.py)
checks 32,768 replacements and a near miss in the body at the provider.

## Mixed code and regex policies

Run `python -I benchmarks/litellm/named_mask.py --with-code` with the
[baseline](mixed-before.csv) wheel from `284b580` and the
[candidate](mixed-after.csv) wheel in the same environment as above.
The [workload](named_mask.py) adds a single protected 32-byte fragment
that is absent from the inputs. It checks every replacement and rule name.
Previously, just configuring a code index triggered a Python scanner restart
for every regex match. Fields without code hits now use native masking.

| 1 MiB field, 16 regexes | Before p50 µs | After p50 µs | After p99 µs |
|---|---:|---:|---:|
| Clean | 158.67 | 135.08 | 168.13 |
| 1 match/KiB | 2261.46 | 318.65 | 366.96 |
| 32 matches/KiB | 59017.94 | 2861.23 | 3085.17 |

All 18 medians decreased in this run. Tail latency varied. For 1 KiB,
16 rules and one match, p99 rose from 2.75 to 13 µs. These timings
measure `NamedRules.mask` with audit names, excluding HTTP and the proxy.
The [live proxy test](../../integration/optional/test_dense_masking.py)
separately checks that a protected fragment after 32,768 regex matches
blocks the request without sending any provider bytes. The gateway can
deny on the code hit before building replacements or audit names.

### Tool result history

Run `LITELLM_LOCAL_MODEL_COST_MAP=True python -I benchmarks/litellm/results.py` with each release-mode wheel installed in the same environment. The [callback benchmark](results.py) submits a Chat tool message and its extracted text to the decorated unified hook. It checks the verdict and unchanged clean output on every call. It excludes HTTP, extraction, model calls and policy compilation.

On Apple M2, Python 3.12.11 and LiteLLM 1.113.0, the [reference decoder at 94f6c90](results-before.csv) and [native flat string map path](results-after.csv) ran consecutively with one caller, 10 warmups and 200 samples per case. Both files include wall p50/p95/p99 and mean process CPU time in microseconds. The 1 MiB clean near miss fell from 880 to 88 µs median. A final escaped match fell from 826 to 92 µs and repeated matches from 812 to 54 µs. The 64 B cases went from 13–15 to 9–10 µs. At that revision, a long run of escaped newlines used the reference decoder and rose from 978 to 1,007 µs median and 1,108 to 1,217 µs p99 in this run. Retest tail latency under your own traffic.

### Dense JSON escapes

On the same M2 setup, install the baseline wheel at `bc551c6`, the candidate twice, then the baseline again. Run the expanded [results.py](results.py) from this checkout in a fresh process after each install. The [four runs](escape-runs.csv) include 10 warmups and 200 timed calls per case per run. The table reports the mean of the two run medians for each wheel, in µs.

| 1 MiB tool result | Baseline | Candidate |
| --- | ---: | ---: |
| Repeated escaped newlines | 1,040 | 224 |
| Tab-separated rows | 1,684 | 1,199 |
| Quoted log lines | 1,506 | 1,090 |
| Mixed short escapes then a protected value | 1,515 | 588 |
| Repeated Unicode escapes | 841 | 859 |

The Rust decoder consumes adjacent short escapes together. Long Unicode escape sequences still fall back to Python. The 64 B clean control went from 9.68 to 9.75 µs. Tail latency varied between runs, particularly for tab-separated rows. These measurements cover the callback with a single caller. The [proxy tests](../../integration/test_litellm_unified.py) separately verify dispatch and blocking over HTTP.

### Concurrent tool fields

Run `python -I benchmarks/litellm/result_threads.py native` with the [baseline wheel at eb2d9f1](threads-before.csv) and [candidate wheel](threads-after.csv) installed in turn. Run the same command with `python` as the final argument for [CPython JSON and re](threads-python.csv). This isolates the decoded field check. Raw text scanning, LiteLLM, HTTP and scheduling before a worker starts are excluded. Both implementations use the same ASCII case-insensitive pattern on separate decoded fields. Each thread alternates an escaped late match with an escaped near miss and checks every verdict.

On Apple M2 and Python 3.12.11, four threads checking plain 256 B results went from 341k to 2.22M checks/s when the binding kept the GIL for small inputs. The Python reference handled 292k/s. The native path still releases the GIL above 256 B. For 1 MiB plain results it handled 42,938/s versus 41,269/s before. For 256 B Unicode-heavy inputs, Python won at 354k/s versus 288k/s. The native fallback for nested 1 MiB results reached only 1,198/s and had 25 ms p99.

Each thread warms up eight times then runs 20,000 small or 120 large checks. Throughput includes thread scheduling between first start and last finish. Percentiles time individual calls in µs. Mean thread CPU per check includes timing and verification. RSS is the cumulative process peak in KiB, including the runtime, fixtures and timing samples. One run per engine cannot establish a stable tail latency bound.

### Nested tool results

The [thread benchmark](result_threads.py) now also covers a two-block JSON array and a nested payload with integer metadata. Use the commands above with this script for all three runs. The following 1 MiB figures use four Python threads on Apple M2 with CPython 3.12.11. They measure decoded field checks per second. Each column links to all 24 cases with latency percentiles, CPU and process peak RSS.

| Case | [Before at 3255fa4](nested-before.csv) | [Nested decoder](nested-after.csv) | [Python JSON and re](nested-python.csv) |
| --- | ---: | ---: | ---: |
| Nested object | 1,229 | 42,977 | 214 |
| Array of text blocks | 1,230 | 40,508 | 212 |
| Integer count and nested text | 1,229 | 38,518 | 214 |
| Plain string in one object | 42,524 | 43,425 | 213 |
| Repeated Unicode escapes | 1,266 | 1,209 | 693 |

Nested inputs previously returned to Python for decoding under the GIL. The Rust path checks each decoded key and value in order while borrowing unescaped strings. The nested object p99 went from 30.9 ms to 116 µs. The Unicode-heavy fallback regressed from 5.65 to 7.12 ms p99 in this run. All three runs checked the same number of matches and near misses with zero verdict differences. These isolated measurements exclude gateway overhead and transport.

### Unicode tool fields

The [decoded field benchmark](result_threads.py) adds escaped Korean, UTF-16 surrogate pairs and a mixture of short escapes and Unicode. Run the concurrent tool field commands above with this script. For a second Python implementation install `orjson==3.13.0` and `regex==2026.12.19`, then run `python -I benchmarks/litellm/result_threads.py orjson-regex`. Each engine checks identical valid inputs for the same ASCII case-insensitive pattern. The orjson comparison only applies to valid fixtures with unique keys because that decoder drops duplicate keys.

The table shows 1 MiB checks/s with four Python threads on Apple M2 and CPython 3.12.11. The linked CSV files give latency percentiles, CPU time and cumulative peak RSS for 36 cases per implementation.

| Payload | [Before at ea5e1d5](unicode-before.csv) | [Candidate](unicode-after.csv) | [Python JSON and re](unicode-python.csv) | [orjson and regex](unicode-orjson.csv) |
| --- | ---: | ---: | ---: | ---: |
| ASCII as Unicode escapes | 1,266 | 9,850 | 690 | 2,221 |
| Escaped Korean | 1,027 | 7,295 | 671 | 1,728 |
| Surrogate pairs | 1,310 | 9,660 | 1,039 | 2,119 |
| Mixed escapes | 741 | 4,844 | 400 | 1,111 |
| Short log rows | 2,763 | 4,045 | 197 | 2,093 |

The previous decoder handed strings back to Python after 32 Unicode escapes. The new path validates each complete escape in Rust and copies short ASCII runs between escaped delimiters. For escaped ASCII, p99 fell from 6.33 ms to 513 µs. The candidate exceeded both Python implementations in throughput on all 36 cases in this single run. It improved on the previous wheel in 29 cases. One-thread plain 1 MiB p50 rose from 64.2 to 67.7 µs. These measurements cover only the decoded check, with equal numbers of matches and near misses. They exclude HTTP and the rest of the guardrail.

## Decoded text callbacks

The [text benchmark](text_fields.py) passes a fresh Python string to
`StreamRedactGuardrail.apply_guardrail` for each decision. The hook can
borrow an ordinary ASCII string when there is no protected-code index.
Request masking can also skip collecting rule IDs for the audit report.
The reporting API still returns every name. Non-ASCII text keeps the
original byte path to avoid retaining an additional UTF-8 cache on the
caller's object. A match in a response still blocks even with masking
configured.

On Apple M2, Python 3.12.11 and LiteLLM 1.113.0, the installed
[previous wheel built from the checkout](text-before.csv) and
[candidate wheel](text-after.csv) gave the following results for 1 MiB.
The baseline uses the Rust and Python sources in `82d11d4`. Each row
shows p50 in microseconds and peak traced Python allocation in bytes.

| Operation | Input | Before µs | After µs | Before bytes | After bytes |
| --- | --- | ---: | ---: | ---: | ---: |
| Request check | Clean near miss | 40.292 | 23.917 | 1,050,201 | 1,974 |
| Request check | Late hit | 48.125 | 24.666 | 1,051,257 | 3,793 |
| Request mask | Late hit | 129.333 | 121.625 | 3,146,861 | 2,098,244 |
| Request mask | 8,192 hits | 851.125 | 836.959 | 3,302,524 | 2,245,682 |
| Request mask | Unicode and late hit | 976.709 | 1016.000 | 8,389,863 | 8,389,855 |
| Response check | Clean near miss | 39.292 | 23.542 | 1,050,201 | 1,974 |

These are two sequential local runs. Unicode masking was 4% slower and
several small mask cases had higher p99. Repeat on your host. The Python
allocation measurement uses a separate `tracemalloc` call and excludes
the original field, native allocations and process RSS. The 200 timed
calls follow ten warmups. They exclude initial decoding, HTTP and model
time. Each call checks the complete output or expected denial. The dense
fixture has an ID every 128 bytes. A denial can finish early, while a
mask must process all matches.

Run from the repository root with the wheel and proxy installed in an
isolated environment. Use the same versions for both builds.

```sh
LITELLM_LOCAL_MODEL_COST_MAP=True LITELLM_TELEMETRY=False \
  python -I benchmarks/litellm/text_fields.py > text-fields.csv
python -I integration/optional/test_dense_masking.py -v
```

### Fixed-width identifiers

When a whole policy uses the same ID layout, the scanner can search for
the delimiter and verify only plausible candidates. Each end can require
an ASCII word boundary independently. Mixed boundary requirements keep
the general regex matcher. The Python hook now decodes the masked output
straight into a Python string, skipping the temporary Python bytes object.

These are sequential local wheel measurements on Apple M2, CPython 3.12.11
and LiteLLM 1.113.0. Each cell is p50 in µs on a 1 MiB field. The columns
isolate the scanner change from the Python conversion.

| Workload | Before (12de102) | Scanner only (540683f) | Both |
| --- | ---: | ---: | ---: |
| Request mask, clean | 23.833 | 23.917 | 23.834 |
| Request mask, late hit | 121.917 | 122.583 | 100.625 |
| Request mask, 8,192 hits | 824.125 | 357.042 | 327.333 |
| Request mask, Unicode and late hit | 977.792 | 977.459 | 977.416 |
| Audit, one rule, 32,768 hits | 3140.396 | 1157.042 | 1157.624 |
| Audit, 16 rules, 32,768 hits | 2655.208 | 1614.396 | 1613.250 |

For the dense request mask, p99 fell from 890.209 to 376.833 µs and
peak traced Python allocations fell from 2,245,682 to 1,124,319 bytes.
The 256 B clean mask barely changed (10.708 to 10.792 µs), and dense
256 B p99 rose from 16.083 to 16.458 µs. These single-process callback
numbers exclude network time and do not measure concurrent throughput.

Use the decoded text commands above for the right-boundary policy
`DEMO-[0-9]{6}\b`. For unanchored IDs, run
`python -I benchmarks/litellm/named_mask.py` on each wheel. This second
workload checks every returned rule name and marker over 100 timed calls
after five warmups. It does not use the private gateway conversion.

| Raw measurements | Before | Scanner only | Both |
| --- | --- | --- | --- |
| [24 callback cases](text_fields.py) | [CSV](boundaries-masked-before.csv) | [CSV](boundaries-masked-ids.csv) | [CSV](boundaries-masked-pyo.csv) |
| [18 audit cases](named_mask.py) | [CSV](boundaries-report-before.csv) | [CSV](boundaries-report-ids.csv) | [CSV](boundaries-report-pyo.csv) |

## OpenAI tool arguments to MCP

For a 1 MiB clean argument, cProfile attributed about 47 of 52 ms over
60 calls to CPython's raw JSON decoder. The new decoder reconstructs
ordered dictionaries directly for ASCII JSON objects containing up to
16 string pairs, including escaped Unicode. It hands other shapes to the
strict Python decoder. Both paths check the original text and decoded
fields before dispatch. Long runs of JSON whitespace in embedded documents
also benefit from skipping 32 identical bytes at a time.

Run [mcp_arguments.py](mcp_arguments.py) with
`python -I benchmarks/litellm/mcp_arguments.py` after installing each
release-mode wheel. The paired runs used an Apple M2, Python 3.12.11,
LiteLLM 1.113.0 and MCP 2.4.0. The same synthetic policy
`DEMO-[0-9]{6}` handled 256 B and 1 MiB inputs with one or four threads.
Each thread warms up five times. Each row then records 200 calls total.
Latency covers the guard, real LiteLLM converter on allowed requests,
in-memory tool and result processing. There is no network or model.
Throughput and worker CPU include verification of each result, forwarded
arguments and call count. RSS is the cumulative process high-water mark.

| Input | Workers | [Baseline ebfe607](mcp-arguments-before.csv) p50 µs | [Candidate](mcp-arguments-after.csv) p50 µs |
| --- | ---: | ---: | ---: |
| 256 B clean | 1 | 11.63 | 9.92 |
| 1 MiB clean | 1 | 814.75 | 127.31 |
| 1 MiB escaped match at end | 4 | 3166.21 | 348.85 |
| 1 MiB repeated newline escapes | 1 | 1746.96 | 926.46 |
| 1 MiB dense escaped matches | 1 | 1068.85 | 541.75 |
| 1 MiB space-padded embedded JSON | 1 | 2366.29 | 171.02 |
| 1 MiB literal Korean | 1 | 773.81 | 774.38 |

An exploratory [decoder-only run](mcp-arguments-flat.csv) still took
1980 µs for the padded document, prompting the whitespace change.
The final pair passed all 7,200 timed decisions per wheel with zero
denied dispatches. Throughput rose in 30 of 36 cases. The four-thread
1 MiB early raw denial fell from 238k to 216k calls/s despite bypassing
the decoder. Mixed integer and literal Unicode inputs still use Python.
Four-thread integer p99 rose from 3.55 to 6.11 ms. Tails are sensitive
to scheduling with only 200 samples. See the [HTTP integration tests](../../integration/optional/test_litellm_clients.py)
for checks at the wire boundary.

## Repeated JSON escapes

For 60 LiteLLM calls with approximately 1 MiB of newline escapes each,
cProfile attributed 52 of 57 ms to the native argument decoder. After
batching identical escapes it attributed 7 of 12 ms to that function.
The decoder probes only the first escape of a string with at least
384 bytes remaining in the input. It checks that each 96-byte block
repeats the same validated scalar. A different escape, a partial block
or an invalid suffix still goes through ordinary validation.

Repeat the [argument workload](mcp_arguments.py) above with the wheel at
`d3864ab` and the candidate. Separately run
`python -I benchmarks/litellm/result_threads.py native` on each wheel and
`python -I benchmarks/litellm/result_threads.py orjson-regex` for the
[decoded field workload](result_threads.py). Each thread alternates a
match and a near miss, with 20,000 calls at 256 B and 120 at 1 MiB.
Only this second workload compares with orjson 3.13.0 and regex 2026.12.19.
It uses valid documents with unique keys and excludes network and gateway
processing. The two workloads use different input distributions.

| Workload | Baseline | Candidate | orjson + regex |
| --- | --- | --- | --- |
| MCP dispatch | [CSV](runs-dispatch-before.csv) | [CSV](runs-dispatch-after.csv) | — |
| Decoded fields | [CSV](runs-fields-before.csv) | [CSV](runs-fields-after.csv) | [CSV](runs-fields-orjson.csv) |

On the same M2, single-thread 1 MiB dispatch p50 fell from 926 to 160 µs
for repeated newlines and from 405 to 113 µs for repeated escaped ASCII.
The clean median stayed at 127 µs. Dispatch throughput rose in 23/36
cases. Dense escaped matches slowed from 542 to 578 µs, the only
throughput loss over 5% in this pair. A separate run overlapping local
gateway tests also showed lower throughput for several four-thread cases.

Decoded field throughput exceeded orjson + regex in 36/36 cases
and exceeded the previous wheel in 16/36. Four-thread 1 MiB repeated
surrogate pairs reached 37,590 checks/s versus 9,541 previously and
2,300 for orjson + regex. Alternating Korean escapes took 526 µs versus
507 µs previously on one thread. All measured decisions agreed with
the fixtures and denied calls never reached the in-memory tool. The
[loopback test](../../integration/optional/test_litellm_clients.py) checks
for zero additional tool POSTs and provider bytes on rejected tails.

## Mixed MCP arguments

Use the current [dispatch harness](mcp_arguments.py) with each release-mode
wheel on the M2 setup above. Run each command in a separate process.

```sh
# Baseline 0e95954 and candidate, in turn
python -I benchmarks/litellm/mcp_arguments.py --scalars
# Candidate with orjson 3.13.0 in the benchmark process
python -I benchmarks/litellm/mcp_arguments.py --scalars --decoder orjson
```

The extra cases combine a large note with a negative integer, boolean
flags and a null cursor, with or without a late escaped match. A trailing
float and nested object exercise Python fallback. All 52 cases retain the
same policy, LiteLLM call converter, synthetic tool and result handling.
In addition to checking verdicts and dispatch counts, the harness checks
top-level key order and exact value types to catch boolean/integer swaps.
These checks contribute to throughput and CPU. Callback latency excludes
the checks.

The orjson control replaces just the argument decoder on these valid
unique-key fixtures. It retains StreamRedact's raw and decoded checks.
This comparison measures the cost of choosing a decoder inside the same
wrapper. orjson silently accepts duplicate keys, so the substitution is
confined to the benchmark.

| Measurement order | Baseline | Candidate | orjson control |
| --- | --- | --- | --- |
| Baseline first | [CSV](checkedscalar-before.csv) | [CSV](checkedscalar-after.csv) | [CSV](checkedscalar-orjson.csv) |
| orjson first, baseline last | [CSV](revscalar-before.csv) | [CSV](revscalar-after.csv) | [CSV](revscalar-orjson.csv) |

Single-thread 1 MiB p50 ranges across both runs, in µs, rounded to
the nearest µs. Each process checked 10,400 timed decisions with no
mismatches or denied tool executions.

| Fixture | Baseline | Candidate | orjson |
| --- | ---: | ---: | ---: |
| Integer at end | 823–824 | 128–141 | 296–325 |
| Flags and null cursor | 804–809 | 129–140 | 297–301 |
| Flags with late escaped denial | 801–805 | 129–139 | 288–309 |
| Dense escaped matches | 578 | 596–623 | 330–349 |
| Trailing float | 804–824 | 824–885 | 301–308 |

Candidate throughput exceeded baseline in 32 then 26 of 52 cases.
It exceeded the orjson control in 19 then 21 of 26 large cases.
Performance varied with run order, especially at 256 B and for
four-thread tails. For example, the nested-last candidate p99 at
four threads was 29.53 ms then 6.02 ms. The flat scalar gain held
in both runs. Dense escapes and general Python fallback remain slower
than the orjson control on one thread.

## Early denial of escaped MCP arguments

When an ASCII JSON argument is at least 256 KiB, the guard still checks
the entire raw spelling for a match first. On a raw miss outside an audit
context it can inspect up to 32 KiB of input for an escaped first string
value. Only a settled hit from the streaming scanner can deny early. The
guard never treats the end of this prefix as a word boundary. A miss,
incomplete escape or unsupported shape goes through normal decoding and
all policy checks. Audited requests keep their original rule ordering.

Run the [same synthetic converter benchmark](mcp_arguments.py) on the
M2 setup above with each wheel. Each run checks 200 timed calls per case,
including controls with an early escaped match and a dense near miss.

```sh
python -I benchmarks/litellm/mcp_arguments.py --scalars --prefix
python -I benchmarks/litellm/mcp_arguments.py --scalars --prefix --decoder orjson
```

| Valid unique keys | Baseline 2a7c53d | With early denial |
| --- | --- | --- |
| Installed decoder | [CSV](prefix-before-installed.csv) | [CSV](prefix-after-installed.csv) |
| orjson decoder control | [CSV](prefix-before-orjson.csv) | [CSV](prefix-after-orjson.csv) |

With the installed decoder, one-thread 1 MiB p50 fell from 599 to 52 µs
for dense escaped matches and from 137 to 16 µs for a single early
escaped match. Four-thread dense p99 fell from 1,035 to 86 µs.
Both decoder choices benefit because the guard can reject before either
decoder runs. All 48,000 timed verdicts agreed with the fixtures, with
zero denied tool executions.

Throughput rose in 42 of 60 cases with the installed decoder. A negative
probe costs extra work. Four-thread dense near-miss p50 rose from 717 to
835 µs. At one thread orjson with the same guard still wins that case
(369 versus 625 µs), floats and nested objects. The [HTTP checks](../../integration/optional/test_litellm_clients.py)
verify denials at the tool and provider boundaries separately from timing.

## Responses call selection

A caller may authorize one function in a turn containing many calls.
The checkout [Responses adapter](../../docs/interceptors.md#openai-responses-and-mcp)
reads routing fields directly from SDK objects. To isolate the cost of
turning every item into a dictionary, run both modes on the same wheel.

```sh
python -I benchmarks/litellm/mcp_arguments.py --responses dump
python -I benchmarks/litellm/mcp_arguments.py --responses direct
```

The [harness](mcp_arguments.py) constructs an OpenAI Python 3.74.1 Response
before timing. The authorized call comes last, following zero or 31
unselected calls to a different tool. The [dump control](response-dump.csv)
first invokes `model_dump(mode="python")` inside the timed region.
The [direct path](response-direct.csv) receives the original SDK object.
Both run the same guard, LiteLLM converter, counting tool and result
inspection. Neither measurement includes HTTP or model inference.

Using the M2 configuration above, the two arms agreed on all 14,400 timed
decisions per arm, with zero unselected or denied calls executed. With
32 output items and one worker, clean 256 B p50 went from 40.56 to
19.58 µs. Clean 1 MiB p50 went from 169.54 to 138.21 µs. The direct
path had higher throughput in 70/72 cases. The two losses were both
four-worker, single-item, 1 MiB cases. Late escaped denial went from
11,583 to 11,516 calls/s and repeated newlines from 9,795 to 9,757.
These are single-run measurements with 200 samples per case.

## Messages input copies

The [Anthropic Messages adapter](../../docs/interceptors.md#anthropic-messages-and-mcp)
receives an SDK tool block with an already decoded input. To isolate
the cost of owning that input, the [harness](mcp_arguments.py) changes
only the copy operation in a fresh process. It compares a [private copy
of dictionaries and lists](messages-snapshot.csv) with encoding and
decoding the same valid values using [Python json](messages-json.csv)
or [orjson 3.13.0](messages-orjson.csv).

```sh
python -I benchmarks/litellm/mcp_arguments.py --scalars --messages snapshot
python -I benchmarks/litellm/mcp_arguments.py --scalars --messages orjson
python -I benchmarks/litellm/mcp_arguments.py --scalars --messages json
```

This run used the M2 setup above and Anthropic Python 2.23.0. Each
process ran 52 cases with 200 timed calls each. Sizes refer to the
original serialized argument. The SDK object is prepared once per
case and reused. The private copy shares immutable strings, so repeated
calls can benefit from cached UTF-8. Timing includes tool selection,
input checks, LiteLLM's converter, an in-memory tool and result handling.
It excludes stream validation, the initial SDK decode, transport and
any final serialization by an MCP client.

| One worker, p50 in µs | json | orjson | Container copy |
| --- | ---: | ---: | ---: |
| 256 B clean | 14.04 | 11.50 | 11.38 |
| 256 B late denial | 5.71 | 3.50 | 3.75 |
| 1 MiB clean | 3,163.38 | 332.52 | 24.42 |
| 1 MiB nested object at end | 3,149.56 | 332.54 | 25.67 |
| 1 MiB late denial | 3,153.48 | 322.96 | 16.29 |

The private copy had higher throughput than json in 52/52 cases and
orjson in 39/52. All 13 losses to orjson were small inputs. All
31,200 timed calls agreed on the expected verdict, with no execution
on denied inputs. The adapter separately rejects non-JSON types,
aliases and cycles. Those inputs are outside this timing comparison.

## Messages stream validation

A streamed Messages turn supplies both partial JSON and SDK snapshots.
The guard checks the raw deltas against the final input before dispatch.
In a cProfile run of 30 clean 1 MiB inputs with 8,192-character fragments,
Python JSON decoding took 25 of 31 ms. With 256-character fragments,
event handling dominated. The new path handles active tool deltas
directly, validates flat ASCII JSON scalars in Rust and retains the
strict Python decoder for other shapes.

Run the current [harness](mcp_arguments.py) with the wheel at
`902d895` and the candidate installed in turn.

```sh
python -I benchmarks/litellm/mcp_arguments.py --messages stream
```

On the same M2 setup, each run replays synthetic SDK-style events
and a final Anthropic SDK Message. It includes stream validation, MCP
argument checks, LiteLLM conversion, in-memory tool execution for allowed
calls and result checks. It excludes SDK event construction, network and
model latency. Fragment limits count Python characters. On ASCII input
the same numbers also count bytes.

| Clean 1 MiB | Workers | [Before](stream-before.csv) p50 / p99 µs | [After](stream-after.csv) p50 / p99 µs |
| --- | ---: | ---: | ---: |
| 256 characters | 1 | 2,081 / 2,985 | 824 / 934 |
| 256 characters | 4 | 8,187 / 12,458 | 3,289 / 3,477 |
| 8,192 characters | 1 | 907 / 1,216 | 191 / 238 |
| 8,192 characters | 4 | 3,625 / 4,212 | 751 / 967 |

Both wheels passed all 14,400 timed decisions per run, including zero
executions on denied calls. Throughput rose in 68 of 72 cases. The four
losses were literal Korean inputs on the Python fallback, all below 3%.
Dense one-MiB denials at four workers and 256-character fragments
had higher median latency (2,243 to 2,337 µs) even as throughput rose.
The [SDK tests](../../integration/optional/test_litellm_clients.py)
also cover truncation, duplicate keys, wrong block indices and mismatched
terminal snapshots with both synchronous and asynchronous streams.

## Compare MCP dispatch

Run the first command with Python alone to audit the checked-in results.
For a new run, use the installed checkout with the SDKs and LiteLLM versions
from [the route workflow](../../.github/workflows/litellm-routes.yml).
Choose an output directory that does not exist yet.

```bash
python -I benchmarks/litellm/mcp_matrix.py
python -I benchmarks/litellm/mcp_matrix.py --run dist/mcp-smoke --smoke
python -I benchmarks/litellm/mcp_matrix.py --run dist/mcp-full
```

The checkout Python job runs 540 rows in ten fresh processes, including
72 streamed Messages rows without a live baseline. The archived report
also compares these with the previous wheel. Each row has 16 timed calls
in smoke mode or 200 in full mode after warmup. The synthetic sink checks
the exact allowed arguments and receives no denied calls. Use the separate
HTTP tests above for provider byte counts. Smoke p99 is the maximum of
16 observations. Timing differences never fail CI.

The report counts throughput wins and shows the median of per-case
candidate/baseline calls per second. A throughput drop and a p99 increase
can occur in different rows. Look up the individual CSVs for p50, p95,
p99, thread CPU time and process high-water RSS. Each comparison holds
the policy fixed and changes one operation.

- Chat compares the installed decoder with orjson on valid unique keys.
  The orjson substitution does not enforce duplicate rejection.
- Responses compares direct selection with dumping the entire SDK object.
- Messages compares the private copy with JSON and orjson round trips.
- Stream replays recorded event shapes, excluding SDK parsing and transport.

These are within-route comparisons. The archived Chat result has only
30 throughput wins in 60 cases versus orjson, with 19 losses above 5%.
See [the input breakdown](#early-denial-of-escaped-mcp-arguments).

## Decimal tool arguments

A tool sends a long note and a weight of 0.5. Previously the trailing
fraction sent the entire object back through Python JSON decoding. In
100 profiled one-worker calls with a 1 MiB input, Python raw_decode took
79 of 86 ms. Rust now validates the token and passes just the original
number to Python for rounding. The same profile took 16 ms in total.
Signed zero, exponents and rounding follow the existing Python decoder.
Overflow, malformed numbers and restricted decoded values do not reach
the tool. See the [dispatch tests](../../integration/optional/test_litellm_clients.py).

Run the commands under [early denial](#early-denial-of-escaped-mcp-arguments)
with each installed wheel on the M2. This run used Python 3.12.11, LiteLLM
1.115.0.dev1 and orjson 3.13.0. Each cell shows p50 / p99 microseconds
over 200 timed calls to the in-memory sink. The orjson substitution
measures valid unique keys only and cannot enforce duplicate rejection.

| Input | Workers | [Before d189ebe](decimal-before.csv) | [After](decimal-after.csv) | [orjson control](decimal-orjson.csv) |
| --- | ---: | ---: | ---: | ---: |
| 256 B | 1 | 12.79 / 17.67 | 10.92 / 11.17 | 10.88 / 11.25 |
| 256 B | 4 | 12.79 / 18.79 | 10.88 / 16.63 | 10.88 / 17.08 |
| 1 MiB | 1 | 825 / 921 | 129 / 156 | 298 / 461 |
| 1 MiB | 4 | 3,194 / 5,950 | 487 / 556 | 1,266 / 1,688 |

Across the 60 cases throughput increased in 46 versus the previous
wheel and 38 versus orjson. Two four-worker 1 MiB cases lost over 5%
versus the previous wheel (escapes and dense matches). The median
throughput ratio was 1.007 across all workloads. All 36,000 decisions
matched the expected outcomes with no denied tool executions.

## Nested tool options

For a tool with a long note and a final `{"config":{"include":true}}`
option, the strict Python decoder previously read the entire note again.
The typed decoder now builds a private dictionary for each object and
checks duplicate keys separately in each scope. Arrays and oversized
trees still use the full decoder. See [the bounds](../../docs/interceptors.md)
and [dispatch tests](../../integration/optional/test_litellm_clients.py).

The same setup and commands as [the decimal comparison](#decimal-tool-arguments)
gave these p50 / p99 times in microseconds on the `nested-last` fixture.
Profiling 100 one-worker calls at 1 MiB attributed 79 of 87 ms to
raw_decode before the change. The new profile took 16 ms overall.

| Input | Workers | [Before 274e357](metadata-before.csv) | [After](metadata-after.csv) | [orjson control](metadata-orjson.csv) |
| --- | ---: | ---: | ---: | ---: |
| 256 B | 1 | 12.63 / 17.92 | 11.08 / 11.75 | 10.83 / 11.17 |
| 256 B | 4 | 12.63 / 18.92 | 11.04 / 17.17 | 10.83 / 16.92 |
| 1 MiB | 1 | 824 / 904 | 129 / 147 | 297 / 384 |
| 1 MiB | 4 | 2,917 / 5,942 | 485 / 567 | 1,264 / 1,649 |

All 36,000 timed decisions agreed, including no denied tool executions.
Across all 60 workloads the median throughput ratio versus the previous
wheel was 1.000. Throughput rose in 30 cases and fell by over 5% in five.
Against orjson there were 27 wins and 11 losses above 5%. The gain is
specific to these nested options. The smaller orjson controls still had
lower median latency on both thread counts.

## Repeated escaped records

The `dense-miss` fixture repeats a near miss with a Unicode escape and
a delimiter. The first escape may start a repeated unit with plain text.
The decoder checks the escape, the intervening bytes and at least two
identical blocks before copying the decoded unit. It resumes parsing at
the first unconsumed byte. The [client tests](../../integration/optional/test_litellm_clients.py)
check a protected value and invalid syntax after over 1 MiB of clean records.

Using the [decimal comparison](#decimal-tool-arguments) setup, profiling
100 one-worker 1 MiB calls attributed 56 ms to the typed decoder before
and 11 ms after. Here are p50 / p99 times in microseconds.

| Input | Workers | [Before 9501a16](records-before.csv) | [After](records-after.csv) | [orjson control](records-orjson.csv) |
| --- | ---: | ---: | ---: | ---: |
| 256 B | 1 | 10.17 / 10.88 | 10.29 / 10.54 | 10.13 / 10.54 |
| 256 B | 4 | 10.56 / 16.67 | 10.21 / 16.46 | 10.21 / 16.08 |
| 1 MiB | 1 | 625 / 714 | 187 / 219 | 366 / 462 |
| 1 MiB | 4 | 842 / 962 | 381 / 525 | 1,333 / 1,430 |

Across all 60 workloads throughput rose in 38 versus the previous wheel
and 39 versus orjson. Four cases lost over 5% versus the previous wheel.
The largest loss was 29% on four-worker clean 1 MiB input, which never
enters the new escape handler. All 36,000 decisions matched expectations
with zero denied executions. Gains on repeated records do not establish
the same performance on irregular log data.

An additional 36,000 calls in reverse order
([orjson](records-reverse-orjson.csv), [candidate](records-reverse-after.csv),
[previous](records-reverse-before.csv)) showed 29 throughput wins versus
the previous wheel and 31 versus orjson. Four-worker clean throughput was
within 1% of the previous wheel. The 1 MiB near miss still improved from
626 to 187 µs at one worker and 842 to 428 µs at four (p50).

## Irregular Unicode tool arguments

A tool sends variable-length log records with JSON escapes for tabs, quotes,
Korean text and surrogate pairs. A nested field at the end decides whether
the call can proceed. Half the cases start with a repeated plain record.
The installed guard used to construct a Python string and encode it as UTF-8
again to scan the decoded text. It can now scan the decoded keys and values
in Rust before allocating the Python object. For long Unicode fields it
decodes bounded pieces at UTF-8 boundaries and joins them once, reducing
large temporary allocations when Python widens the string.

The raw check still runs. A bounded sample on decoded strings only selects
the execution path. Unselected fields still receive the original checks.
Numeric spellings, the function name and embedded JSON remain subject to
Python checks. Audit mode preserves first-hit ordering. See the
[SDK tests](../../integration/optional/test_litellm_clients.py).

Run each command in a fresh process on Apple M2 with Python 3.12.11,
LiteLLM 1.115.0.dev1 and orjson 3.13.0. Use the current harness with each
installed wheel. The baseline is e139902. For the orjson arm use the new
wheel and add `--decoder orjson` to both commands. This bypasses the
native decode-and-check path, applies the same policy to valid synthetic
objects and does not test duplicate-key rejection by orjson.

```sh
python -I benchmarks/litellm/mcp_arguments.py --irregular --samples 128
python -I benchmarks/litellm/mcp_arguments.py --scalars --prefix
python -Es benchmarks/litellm/test_mcp_matrix.py
```

Each comparison uses the median of 24 per-condition ratios across 16 KiB,
2 MiB and 4 MiB inputs with one or four workers. Calls end at an in-memory
MCP sink. They exclude network time. Higher throughput is better. Lower
p99 and thread CPU time per call are better.

| Order | Control | Throughput wins | Throughput ratio | p99 ratio | CPU ratio |
| --- | --- | ---: | ---: | ---: | ---: |
| [Candidate first](unicode-tools/forward/irregular-after.csv) | [Previous](unicode-tools/forward/irregular-before.csv) | 24/24 | 2.06× | 0.49× | 0.58× |
| Candidate first | [orjson](unicode-tools/forward/irregular-orjson.csv) | 24/24 | 2.14× | 0.48× | 0.64× |
| [Candidate last](unicode-tools/reverse/irregular-after.csv) | [Previous](unicode-tools/reverse/irregular-before.csv) | 24/24 | 2.08× | 0.43× | 0.58× |
| Candidate last | [orjson](unicode-tools/reverse/irregular-orjson.csv) | 24/24 | 2.15× | 0.41× | 0.65× |

In the first order, 2 MiB varied single-worker p50 fell from 5.02 to
3.22 ms. Four-worker 4 MiB varied denial p50 fell from 25.05 to 5.68 ms.
Peak RSS is cumulative within each CSV. The median RSS ratio against the
previous wheel was 0.62 then 0.55. The reverse run had two p99 increases
above 5% versus the previous wheel despite throughput gains.

The original 60 cases showed a much smaller effect. Median throughput was
0.993× then 0.988× versus the previous wheel. One case lost over 5% in the
[forward run](unicode-tools/forward/regular-after.csv) and five in the
[reverse run](unicode-tools/reverse/regular-after.csv). No such loss repeated
in both orders. Compare the [forward baseline](unicode-tools/forward/regular-before.csv),
[reverse baseline](unicode-tools/reverse/regular-before.csv), [forward orjson](unicode-tools/forward/regular-orjson.csv)
and [reverse orjson](unicode-tools/reverse/regular-orjson.csv) before
extrapolating to a different workload. All 90,432 timed decisions across
the original and irregular workloads matched the fixtures. Every denied
request produced zero tool executions.

### Concurrent tool arguments

Four Python workers used to hand off the GIL twice in succession for a
short Chat tool argument. The raw check and native object inspection now
each keep the GIL through 32 KiB. Larger arguments release it for the
full scan. A raw match ending strictly inside the first 256 bytes can
deny immediately because its right neighbor is known. Every other large
request still takes the full inspection path.

These are medians of six runs on the M2 using LiteLLM 1.115.0.dev1.
Each run used 4,096 decisions per 16 KiB case and 512 per 1 MiB case.
The valid-input orjson control alternated order with the installed
adapter. For each build the table shows the installed adapter's median
of run-level p99 values in microseconds and its median calls per second.

| Input | Workers | [Previous p99](unicode-tools/latency/before.csv) | [New p99](unicode-tools/latency/after.csv) | Previous calls/s | New calls/s |
| --- | ---: | ---: | ---: | ---: | ---: |
| 16 KiB varied escapes | 4 | 174.19 | 34.65 | 30,040 | 37,133 |
| 16 KiB repeated then varied escapes | 4 | 876.88 | 30.90 | 30,885 | 44,248 |
| 1 MiB early denial | 4 | 239.23 | 0.92 | 285,101 | 1,145,949 |
| 1 MiB integer control | 1 | 150.44 | 156.36 | 6,345 | 6,352 |

Run `python -Es benchmarks/litellm/mcp_latency.py` with each installed wheel
(start with ec47894). These in-process timings include the LiteLLM converter
on allowed calls. They exclude network and queueing before a worker starts
a call. Holding the GIL can delay unrelated Python threads, especially for
expensive policies. The integer control had slightly higher p99. Early
denial stops after the prefix and cannot establish full-body throughput.
