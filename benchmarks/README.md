# Reproduce the StreamRedact benchmarks

[Budget per-policy inspection costs](policy-cost.md) for Chat requests across five policies, three body sizes and both allow and deny outcomes.

For agent DLP comparisons, use the [isolated peer benchmark](peers/README.md). It runs labeled controls, split sessions and separate Rust and HTTP workloads without provider keys.

Run the commands below from the repository root. The checked-in results describe synthetic fixtures on one host. See the [benchmark scorecard](SCORECARD.md) for the measured trade-offs and [full results](results/README.md) for host and fixture details.

## SDK objects in Go

[Compare direct field inspection and marshaled JSON](go-sdk.md) with `./scripts/bench-go-sdk.sh`. Measure Bifrost and kagent separately, including validation, prebuilt tool results, both Go backends and concurrent callers.

## Chat JSON inspection in Go

[Compare JSON readers](go-json.md) on both Go backends with `./scripts/bench-go-json.sh`. It fixes the Rust engine and policy across the two builds and measures the cost of plain, escaped and late-denied tool results.

## Go backend comparison

[Go with WASM and native Rust](go-native.md) uses the same test binary, with separate timings for field scanning and Chat JSON inspection. Run `./scripts/bench-go-native.sh` to include throughput, CPU and RSS for one and four workers.

## Native Rust and embedded WebAssembly

[Compare both hosts](embedding.md) on the same clean log and source with near misses. Run `./scripts/bench-embedding.sh` to collect paired timings, Go allocations, throughput, latency, CPU and process RSS against the previous implementation.

## Local agents, streaming and history

[Reproduce the output hold and turn replay comparison](agent-runtime.md) to measure first response body, completion, throughput, CPU, peak RSS and retained history.

## Coding agent file reads

Use the development wheel or build the base package from the checkout in a fresh virtual environment.

```sh
python -m pip install ./bindings/python
python -I benchmarks/code_excerpts.py > code-excerpts.json
```

The [driver](code_excerpts.py) generates 256 synthetic source files locally. It compares any matching raw window against any matching normalized window at the same numeric width. Raw windows count whitespace. The 96 labeled outcomes cover copies, whitespace edits, partial copies, identifier renames, unrelated code and shared imports. Repeated template variants help expose boundaries. They provide no estimate of production prevalence.

The timed workload is clean test output at 1 KiB, 64 KiB and 1 MiB. One arm feeds 4 KiB chunks into a code scan. Two others call `AgentPolicy.inspect_tool_result` on the same decoded string, using a regex and keyword pair with and without a code index. Each cell has five warm-ups and 100 measured calls in shuffled order. Time includes Python calls and finalization. Throughput uses per-arm active time. CPU is process time, and `index_bytes` counts only the Rust table, normalized sources and their descriptors. [Results](results/README.md#coding-agent-file-reads)

## Reproduce

Use Rust stable with Edition 2024 support and a Python environment with the target LiteLLM checkout's proxy dependencies and its own native extension built.

```sh
cargo test --locked --release
cargo run --locked --release --example bench
cargo build --locked --release -p streamredact-python
ln -sf target/release/libstreamredact_native.dylib streamredact_native.abi3.so
PYTHONPATH="$PWD:/path/to/litellm" python integration/verify.py --live
```

On Linux, use `target/release/libstreamredact_native.so` as the symlink target. The live harness binds to loopback and generates a transient proxy key. Its mock provider receives synthetic test data only. The measurements are nanoseconds per request or scan. The HTTP benchmark runs separate proxy processes with the policy off and on, so it describes observed round trips and does not isolate marginal hook overhead.

## Repeatable load tests

Build release artifacts as above, then install the pinned sampler and build the Rust load driver.

```sh
python -m pip install -r benchmarks/requirements.txt
cargo build --locked --release --example load
PYTHONPATH="$PWD" python benchmarks/load.py > local.jsonl
PYTHONPATH="$PWD:/path/to/litellm" python benchmarks/load.py \
  --modes http-off http-on > http.jsonl
python benchmarks/compare.py local.jsonl
python benchmarks/compare.py new-local.jsonl --baseline local.jsonl --max-regression-pct 15
```

The full matrix changes one dimension from a 64 KiB, two-rule, single-client baseline. It covers 1 KiB to 1 MiB, 2 to 64 total rules, sparse and dense near-miss candidates, 12- and 48-byte proximity windows, and 1, 4 or 16 concurrent clients. `--quick` trims the matrix for a smoke run. Defaults are three independent repeats with two measured seconds each. Run on the same machine with comparable background load and release builds before using a regression threshold.

Each JSONL sample records successful operations per second, p50/p95/p99, process CPU seconds, average CPU cores, CPU microseconds per operation, idle RSS and RSS sampled approximately every 10 ms. Latency quantiles use up to the last 16,384 operations per client. Throughput counts all completed operations. Clients issue one operation at a time, so the result measures closed-loop capacity. There is no independent arrival-rate queue.

Rust and PyO3 pass identical 1 KiB chunks. Local CPU and RSS include the in-process driver and timing storage. HTTP sends a single parsed chat field through a fresh single-worker LiteLLM proxy to a loopback mock, with preflight checks that verify guardrail behavior. HTTP latency includes both hops, and process CPU/RSS count only the proxy. Peak RSS is sampled, and an HTTP on/off difference includes process-level variability. Tests use synthetic nonmatching inputs for timed full scans.

## Isolate the guardrail cost

```sh
cargo run --locked --release --example compare_scan -- 8 75 > core-ab.csv
PYTHONPATH="$PWD:/path/to/litellm" python benchmarks/hook_ab.py > hook-ab.jsonl
cargo build --locked --release --example load
PYTHONPATH="$PWD" python benchmarks/load.py --seconds 1 --repeat 3 \
  --modes rust-reference rust pyo3-reference pyo3 > load-ab.jsonl
```

The scanner uses one compiled multi-pattern search per window for policies that fit the
combined compilation budget. If the combined matcher cannot compile within that budget,
it uses the original per-rule search. Rule priority and match byte offsets follow the same policy semantics. To reproduce the original per-rule backend explicitly, use
`Policy::compile_reference` in Rust or `Scanner(..., reference=True)` in Python.

The direct benchmark alternates reference and optimized executions on the same fixtures,
matching hit offsets before timing. The live benchmark runs a randomized no-op, reference
and optimized hook in one LiteLLM worker with one model and one local mock provider.
It measures the hook body on the server, both wall and thread CPU time, and separately
measures the Python call into the Rust binding. Subtracting the matched no-op arm estimates
incremental policy work inside the callback. The timer excludes dispatcher overhead.
The extra timer around each binding call is benchmark instrumentation. HTTP round trip
includes the rest of the proxy, network and mock provider and is reported independently.

The load matrix compares reference and optimized backends in both direct Rust and PyO3
modes. CPU and RSS refer to the named process and include benchmark machinery. Run these
three experiments sequentially on the same machine to avoid competing for CPU.

To vary only the rule count in the live benchmark, use
`python benchmarks/hook_ab.py --rule-count-sweep --rounds 100 --warmup 15` with the same
`PYTHONPATH` as above. It keeps the input at 64 KiB and grows the two rule types together.

## Compare Python streaming calls with batched scans

Build a release-mode wheel from this checkout with `maturin build --release --locked --manifest-path bindings/python/Cargo.toml` and install it in a fresh virtual environment. Run the benchmark outside the source checkout with `PYTHONPATH` unset.

```sh
python -I /path/to/streamredact/integration/test_stream.py
python -I /path/to/streamredact/benchmarks/python_stream.py \
  --wheel /path/to/streamredact.whl > python-stream.json
```

The benchmark reuses one precompiled two-rule policy and the same presliced chunks in both arms. It checks hit offsets against a positive fixture and times a 64 KiB nonmatching field, so both paths consume every byte. A batch field calls `scan_chunks(chunks)` once. A push field creates one session, calls `push` for each chunk and finalizes it with `finish`. Timing includes the Python loop and session lifecycle and excludes chunk slicing and policy compilation.

Each chunk size has four warm-up pairs and 30 recorded pairs in alternating order by default. Each arm of a pair scans the field the same number of times. The reported p95 is the nearest-rank p95 of those per-round means. It measures variation between rounds. The measured difference per chunk subtracts the batch time from the push time within each pair and divides by fields and chunks. It includes all path differences, including the Python loop, and should be interpreted as the incremental cost relative to batching. The JSON retains every paired elapsed time and the installed binary's SHA-256. When `--wheel` is supplied, it also checks that the installed binary matches the wheel.

The calibration runs an additional paired loop using `push(b"")` on a live empty session versus a Python loop over the same empty chunks with a `pass` body. Session creation, method lookup and finalization are outside these timers. The delta includes the bound method call and PyO3 handling for an empty chunk. It does not include scanning input or producing a hit.

Repeat with `--widths 65536 16384 4096 1024 256 64 8 1` for descending sizes. The [recorded results](results/README.md#python-incremental-calls) include both runs and their raw timings.

## Compare Chat Completions request ingestion

A gateway receives one plain-text Chat Completions request at a time. A synthetic identifier or its near miss is in the final chunk. To measure the local development build, use CPython 3.12 with Rust on PATH. Run these commands from the checkout.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install --config-settings=maturin.build-args=--locked \
  './bindings/python[litellm]' 'litellm[proxy]==1.110.0' -r benchmarks/requirements.txt
.venv/bin/python -I benchmarks/chat_ingress.py --output chat-ingress.json
```

The default records the following experiments on identical uncompressed JSON. The generator emits independent byte buffers as the receiver asks for them. The body sizes include JSON syntax. One regex and one proximity rule share a compiled scanner. Each fixture has three warm-up requests per arm. In each timed round, arm order is randomized with a fixed seed. Raw samples are wall-clock nanoseconds per request.

- **ASGI latency.** `pre_call` reads the Starlette request with LiteLLM's `read_request_body`, runs the installed `StreamRedact.async_pre_call_hook`, and returns a minimal response. `ingress_pre_call` wraps that same app in `ChatDlpIngress`. A streamed allow incurs hold, replay, downstream JSON parsing and the final policy check. A streamed match is returned by the ingress. The ASGI harness omits network and model routing.
- **Components.** `decode_scan` feeds the wire chunks to the Rust Chat decoder and scanner. `field_scan` supplies the decoded message directly to the Rust field scanner. `hold_replay` exercises the actual ingress with a fixed verdict and a draining downstream app, so the timer includes ASGI framing, storage and, on allow, replay. A separate fixture sends the same 96 KiB Unicode field as literal UTF-8 and as JSON escapes. The component timers use independent runs.
- **Memory.** A fresh subprocess for each fixture and measured path imports the same stack and compiles the policy before its idle sample. With one active request at a time, an external process samples RSS about every millisecond for at least eight requests and 250 ms. The JSON retains idle and peak RSS, their difference, and the kernel process high-water mark before and after. RSS includes Python and native allocations and allocator retention. A short spike can fall between samples. Separate untimed requests count bytes in the ingress spool and on replay. Logical disk bytes exclude filesystem cache and do not measure physical disk I/O.
- **Write size.** Alternating paired requests keep the same binary, 64 KiB spill threshold, replay size, one client and final pre-call hook. Changing only the internal write batch compares one disk worker call per input event with 64 KiB coalescing.
- **HTTP latency.** Two routes share one real loopback LiteLLM worker and provider mock. The client sends HTTP/1.1 chunked data. The timer includes opening the client connection, routing, the response body and, for clean requests, the provider round trip. Both routes retain the pre-call hook, and every timed request checks the expected status and provider byte-count change. The transport may regroup the client's chunks into different ASGI receive events. A baseline denial includes LiteLLM's guardrail exception handling and logging. The ingress writes its own HTTP 400 on a match.

Use `--rounds` for ASGI and batching samples, `--http-rounds` for live samples, and `--no-memory` for a quick latency-only run. OS page cache, temporary filesystem, allocator and event-loop implementation can materially affect a repeat. [Recorded measurements](results/README.md#chat-completions-request-ingestion)

## Tune the spool for concurrent uploads

Use the CPython 3.12 environment and development package installed in the preceding section. From the checkout, run the two benchmarks consecutively on an idle host.

```sh
.venv/bin/python -I benchmarks/spool_latency.py --output spool-latency.json
.venv/bin/python -I benchmarks/spool_memory.py --output spool-memory.json
.venv/bin/python -E -s integration/test_chat_ingress.py LiveChatIngressTests.test_concurrent_last_chunk_deny_at_each_spool_threshold -v
```

Both benchmarks use a 1,048,576-byte Chat Completions JSON body, 16 KiB chunks, one identifier regex and one keyword pair. The text ends in a near miss, so every timed request is allowed. They compare the parsed pre-call baseline with 64, 256 and 1,024 KiB per-request spool limits at 1, 4 and 8 concurrent uploads.

The HTTP client runs in a separate process from the live LiteLLM worker and mock. Each wave starts its clients together, waits for all their responses, and checks the number of provider connections and body bytes. The runner randomizes arm order within a block, warms up each arm, and records individual client latencies and wave durations. Throughput divides completed requests by active wave time. The raw file includes per-campaign medians to show run-to-run variation.

The memory benchmark supplies the same data through ASGI to LiteLLM's body reader and final pre-call hook. Each arm and concurrency level runs in three fresh processes. All uploads pause one chunk before EOF, then all parsed messages stay live at a second barrier. An external sampler records RSS at both barriers and at roughly 1 ms intervals. The file records idle RSS, sampled peak and kernel high-water marks. It counts logical spool bytes in memory, the pending write buffer and temporary files separately. Client memory, model routing and the mock provider are outside this measurement.

The wire regression uses a separate mixed workload. It pauses every upload before its last chunk, lets the clean requests reach the provider and then completes the denied request. The test checks that neither upstream connections nor received body bytes increase when the denial completes. [Threshold results and raw data](results/README.md#spool-thresholds-and-concurrency)

## Measure admission checks on allowed uploads

The optional `--with-limits` arm enables a 1 MiB request-body cap and one upload slot per maximum concurrent client. The wire body is exactly 1 MiB and all requests should be accepted. Compare this arm to the same 1 MiB spool with limits disabled. The baseline uses LiteLLM's parsed pre-call guard alone. The driver checks the provider connection count and delivered bytes for every wave. Run with a second seed to see how much the timing varies.

```sh
.venv/bin/python -I benchmarks/spool_latency.py --threshold-kib 1024 --clients 1 8 --with-limits --output ingress-limits.json
.venv/bin/python -I benchmarks/spool_latency.py --threshold-kib 1024 --clients 1 8 --with-limits --seed 9939 --output ingress-limits-repeat.json
```

[Release-candidate measurements](results/README.md#admission-limits-on-allowed-requests)

## Verify the benchmark scorecard

When a maintainer updates [the scorecard](SCORECARD.md), readers should be able to trace every table to a saved run. Run this offline with CPython 3.10+ from the repository root.

```sh
python -I benchmarks/scorecard.py --check
python -I benchmarks/test_scorecard.py
```

The [checker](scorecard.py) recomputes the tables, rejects incomplete paired rounds and mismatched HTTP and RSS fixtures, and exits nonzero on stale output. The [tests](test_scorecard.py) exercise missing and duplicate measurements and a corrupted delivery count. After deliberately replacing a comparable fixture, review the run metadata, update the surrounding analysis as needed and use `python -I benchmarks/scorecard.py --write`. The check reads recorded data only. Use the live drivers above on the same host and build profile for performance regression testing.

## Measure the standalone gateway hop

An operator considering the HTTP sidecar can compare a local mock Chat Completions endpoint directly and through `create_gateway`. This [self-checking driver](gateway.py) requires the same number of complete mock requests and bytes on both clean paths. A prohibited request for each load cell must add zero mock requests and zero bytes.

```sh
python -m pip install './bindings/python[gateway]' -r benchmarks/requirements.txt
python -I benchmarks/gateway.py > gateway.json
```

The mock, sidecar and asynchronous client run in separate local processes. Two distinct synthetic bearer tokens exercise authentication and credential replacement. The sidecar uses the LiteLLM header format and [demo rules](../integration/gateway-policy.json). No gateway product, model, TLS, external network, code index or SSE stream participates. The timing includes JSON parsing, HTTP relay, client scheduling, and scanning. Both arms reuse connections. Each cell runs eight warm-up waves and 256 measured requests per arm, with randomized arm order within each pair of waves. Use `--requests 16` for a smoke check. Throughput divides requests by active wave duration. p95 and p99 use nearest rank. Sidecar CPU uses the change in process CPU time across the timed cell, including idle periods while the client calls the mock directly. RSS samples are taken after each guarded wave and can miss short peaks. Treat p99 as descriptive for this small sample.
