# StreamRedact

**Redact sensitive bytes before they leave your stream.**

StreamRedact is a Rust library for streaming log redaction, JSON masking and data loss prevention in LLM gateways and MCP tools. Use it from Rust, Python, Go or the CLI. A match can span multiple reads.

[**Try streaming redaction in your browser**](https://anencore94.github.io/streamredact/) · [Python and CLI quickstart](#quickstart) · [Rust example](CRATE.md#try-it-in-a-new-project) · [Go SDK](docs/go-sdk.md)

A customer ID arrives in two chunks. Neither chunk matches the whole pattern on its own.

```text
Read 1    customer=DEMO-12
Read 2    3456 status=ready
Replace   customer=[ID] status=ready
```

| What do you need? | Where to start |
| --- | --- |
| Remove or replace IDs as logs arrive | [Streaming regex and literal matching](docs/stream-redaction.md) |
| Mask selected fields in serialized JSON, including escaped text | [JSON paths without a full object tree](docs/json-stream.md) |
| Stop a request before the provider receives any bytes | [Hold the bounded request and inspect it before connecting](docs/egress.md#prove-what-reaches-the-receiver) |

```text
Agent or gateway → final edits → serialize → StreamRedact → compress / sign → TLS → provider
                                            ^ inspect the outgoing body here
```

An MCP interceptor can decide **whether this tool may run**. StreamRedact can check **what will actually leave** after the last rewrite. Use it inside a hook, at the final write, or at both boundaries. No gateway is required.

**[Choose an integration point](docs/egress.md)** · [Run a local HTTP example](docs/egress.md#prove-what-reaches-the-receiver) · [What it cannot guarantee](docs/egress.md#limits)

**5.10–6.21 GiB/s** for [native streaming deletion](benchmarks/results/redact-32/README.md) across 20 frequent-match workloads with 32-byte reads on one Apple M2 thread. The benchmark reuses an output buffer. HTTP, Python and inference are outside the measurement.

| Input you already have | Baseline | StreamRedact path | Speedup |
| --- | ---: | ---: | ---: |
| [JSON body, late match](benchmarks/json-stream/README.md) | 0.638 ms | 0.295 ms | **2.16×** |
| [JSON body, frequent escaped newlines](benchmarks/json-stream/README.md) | 2.369 ms | 0.991 ms | **2.39×** |
| [JSON body, one match per 16 bytes](benchmarks/json-stream/README.md) | 4.465 ms | 4.303 ms | **1.04×** |
| [Bifrost Go request, allowed](benchmarks/go-sdk.md#per-request-cost) | 2.023 ms | 0.155 ms | **13.08×** |

Synthetic 1 MiB decoded fields on Apple M2. Compare within a row. The JSON rows use 8 KiB reads and compare path masking with a full serde_json round trip. The Go row checks SDK fields directly instead of serializing a second copy for inspection. Both arms use the same policy. [Methods, trade-offs and Python results](#performance).

**Need zero provider bytes on denial?** Hold the entire bounded request until it passes. Streaming redaction can release earlier bytes and cannot recall them. Only configured fields are covered.

[Download offline (0.4.0)](https://github.com/anencore94/streamredact/releases/download/v0.4.0/stream-lab.html) · [Demo walkthrough](docs/stream-lab.md) · [README for coding agents](README.agent.md) · [Rust API](docs/stream-redaction.md) · MIT

**[0.4.0 release and Python wheels](https://github.com/anencore94/streamredact/releases/tag/v0.4.0)** · [PyPI 0.4.0](https://pypi.org/project/streamredact/0.4.0/) · [crates.io](https://crates.io/crates/streamredact/0.4.0) · [Changelog](CHANGELOG.md) · [Run a three-route LiteLLM pilot](docs/rollout.md#repeat-a-local-rollout)

**Already running a proxy or log pipeline?** Start with [Envoy authorization](integration/extauthz/README.md), [Envoy request and reply processing](integration/envoy/README.md), [NGINX](integration/kind/README.md), [gRPC](docs/grpc.md), [a custom Collector](integration/collector/README.md) or [Fluent Bit and stock Collector](integration/logs/README.md). These examples ship in the tagged source.

**Working with images or audio?** [Mask a ticket in a PNG and mute one spoken digit in a WAV](examples/media/README.md). The optional offline adapters use OCR coordinates and word timestamps to edit the files. For text-only exports, [filter a support summary or live captions](docs/json-and-media.md).

## Quickstart

Try **Log line** in the [interactive lab](https://anencore94.github.io/streamredact/). Press **Previous** to rewind, then **Next** to follow each read. Switch to **Replace** to keep a visible `[ID]` marker. Choose **Block request** to see zero bytes sent. **Copy code** gives you the equivalent Python example.

Use Python 3.10+ in a virtual environment. For Rust, follow the [runnable Cargo quickstart](CRATE.md#try-it-in-a-new-project).

```sh
python -m pip install 'streamredact==0.4.0'
printf 'ticket DEMO-123456 closed' | streamredact redact --pattern 'DEMO-[0-9]{6}\b'
# ticket  closed
```

For a visible marker add `--replacement '[ID]'` or pass `replacement=b"[ID]"` in Python. Patterns ignore ASCII case by default. Use `(?-i:DEMO-[0-9]{6})` for exact case.

In Python, feed the same ID in two pieces. Append every return value in order, including the final bytes from `finish()`.

```python
from streamredact import Redactor

r = Redactor(patterns=[r"DEMO-[0-9]{6}\b"], replacement=b"[ID]")
out = r.push(b"ticket DEMO-12") + r.push(b"3456 closed") + r.finish()
assert out == b"ticket [ID] closed"
print(out.decode())
```

Omit `replacement` to delete the ID. Keep every return value in order and call `finish()` once per field. The trailing `\b` prevents a partial match on `DEMO-1234567`.

From a checkout, run [five Python recipes](examples/streaming/recipes.py) with `python -I examples/streaming/recipes.py`. The first four print the filtered log, model text, tool result and trace. The last uses a recording sink and shows zero calls on denial and one call for a seven-digit near miss. Parse structured protocols first. Use a fresh redactor per decoded field.

**Already using SSE?** [Replay two text events locally](docs/stream-redaction.md#try-a-split-id-with-httpx-sse) and compare per-event regex replacement with one redactor across events. No model or API key required.

For a chat UI, pass a single response’s decoded text deltas to [`model_strings`](examples/streaming/recipes.py). It yields strings you can append as they arrive. A redactor can split an emoji across output chunks, even when each input was valid text. The recipe keeps one UTF-8 decoder across chunks. Use `model_text` for a byte sink. Both can release earlier output before the stream ends.

| Goal | Where to start |
| --- | --- |
| Scrub a compressed log before sharing it | [Rust gzip filter with flate2](docs/stream-redaction.md#filter-a-gzip-log-with-flate2) |
| Remove matches while forwarding earlier bytes | [Streaming deletion](docs/stream-redaction.md) |
| Replace sensitive values in supported requests | [Check gateway masking before enabling it](integration/gateways.md#check-the-installed-request-masker) |
| Send zero bytes on denial | [Hold the whole request until the verdict](integration/gateways.md) |
| Stop a tool or inspect protected code | [Local agent pilot](docs/pilot.md) |

[![Replay an ID split between two chunks in the offline byte lab](docs/stream-lab.png)](https://anencore94.github.io/streamredact/)

## Performance

- **Already have a field?** [Mask before serializing](benchmarks/json-placement.md). On a 1 MiB log with one late match, avoiding an intermediate JSON copy reduced Python json time from 5.98 to 2.67 ms (2.24×) and orjson from 0.579 to 0.268 ms (2.16×). The final encoding still runs.
- **Already have JSON?** [Edit selected strings in flight](docs/json-stream.md). Unchanged regions keep their original spelling. The [24-case comparison](benchmarks/json-stream/README.md) shows why the gain narrows when replacements dominate.
- **Already have an SDK object?** [Direct Bifrost inspection](benchmarks/go-sdk.md#per-request-cost) reduced Go heap allocation from 6,029,092 to 3,993 bytes per allowed 1 MiB check. Rust allocations and final provider serialization are excluded. The denial case measured 1.63×.
- **Streaming raw bytes?** The [415-case comparison](benchmarks/results/redact-32/README.md) includes the 20 frequent-match cases above. They use 256 KiB fields and fixed layouts. Different regexes, writers and CPUs can change the result.

## Check a coding agent

Inspect tool calls before dispatch or tool results before they enter model context. The [offline agent demo](docs/pilot.md#try-the-offline-demo) includes a renamed pricing function checked against a local code reference. To run the labeled cases, use `streamredact evaluate --demo`.

Expect **4 correct blocks, 4 correct allows, 0 misses and 0 false alarms** across eight synthetic cases. Try the [team pilot](docs/pilot.md) to score your own labeled cases locally and export counts and mismatched line numbers.

**1. Scan a repository before an agent reads it.** Built-in [presets](docs/presets.md) cover common API keys, private keys, JWTs, global contact details, financial identifiers and Korean personal data. Findings show the rule and position, never the value. The exit status is 1 when anything matches.

```sh
streamredact scan --preset secrets --preset pii-kr .
# app/settings.py:2:8: secrets/aws-access-key-id (bytes 20-40)
```

**2. Stop a Claude Code or Codex tool call.** Write a policy, then print a `PreToolUse` hook to merge into your settings ([guide](integration/tool-hooks.md)).

```sh
mkdir -p .streamredact
echo '{"dlp_presets": ["secrets", "pii-kr"]}' > .streamredact/example.json
streamredact-tool-hook --print-config .streamredact/example.json
```

**3. Install the optional proxy adapter** with `python -m pip install 'streamredact[litellm]==0.4.0'`. It checks Chat Completions, Anthropic Messages and Responses requests and replies, including streams ([guide](integration/gateways.md#litellm-on-every-route)).

**Upgrading from 0.3.0?** Version 0.4.0 checks escaped tool arguments and JSON-encoded results that the older unified hook could miss. Replay [your tool history against the exact proxy version](integration/gateways.md#litellm-on-every-route) before enforcement.

**Upgrade to 0.2.2 or later before using LiteLLM request masking.** PyPI 0.2.1 can leave matches after the first 1,000 in a field unchanged in mask mode. On 0.2.1, keep the default `block` action when fields can exceed this limit. [Check your installed masker](integration/gateways.md#check-the-installed-request-masker) before switching. This limit does not apply to the streaming redactor in the quickstart.

```yaml
guardrails:
  - guardrail_name: streamredact
    litellm_params:
      guardrail: streamredact_adapter.litellm.StreamRedactGuardrail
      mode: [pre_call, post_call]
      default_on: true
      dlp_presets: [secrets, pii-kr]
```

## Choose an integration

| Where you can enforce policy | Start here |
| --- | --- |
| Final outbound HTTP body | [Gate the serialized request](docs/egress.md#prove-what-reaches-the-receiver) before compression, signing and transport |
| A repository, CI job or pre-commit hook | `streamredact scan` and the [built-in presets](docs/presets.md) |
| Pi, Claude Code and Codex CLI | [Block a tool before execution](integration/tool-hooks.md) |
| Multi-turn agent | [Inspect ordered text fragments and signal combinations](integration/turns.md) · [Measured costs](benchmarks/agent-runtime.md) |
| Local Pi CLI | [Check file uploads and hold Chat replies until inspected](integration/local-agents.md) |
| Korean financial assistant | [Run the synthetic request, translation, trace and audit scenarios](integration/financial-assistant.md) |
| Private Rust checks and transforms | [Build a separate Rust hook](docs/native-hooks.md) · [Python vs Rust callback measurements](benchmarks/native-hooks.md) |
| Python or Rust agent runtime | [Local tool checks](#try-a-coding-agent-locally) and [incremental Rust scans](#protect-an-excerpt-in-rust) |
| A LiteLLM app calling MCP tools | [Chat](docs/interceptors.md#litellm-mcp-client) · [Responses](docs/interceptors.md#openai-responses-and-mcp) · [Messages](docs/interceptors.md#anthropic-messages-and-mcp) · [Local demo without a model](examples/mcp/litellm_tools.py) · checkout |
| LiteLLM proxy | [Guard every route](integration/gateways.md#litellm-on-every-route), the [strict Chat agent hook](integration/gateways.md#litellm-in-process) or the front proxy |
| Go agent, Bifrost Go SDK, kagent model or JavaScript runtime | [WebAssembly](docs/go-wasm.md) or [native Rust via cgo](docs/go-native.md) for Go |
| Bifrost HTTP gateway | [Run the front proxy](integration/gateways.md#start-the-front-proxy) with a scoped virtual key |
| FastMCP 3 server (checkout) | [Run a local demo](docs/interceptors.md#fastmcp-3-server) to deny a call before execution and mask the returned text, structured content and metadata. |
| MCP gateway | [ContextForge plugin and native Go relay with optional sessions](docs/mcp-gateway.md) · Block calls before dispatch and mask text results from JSON or SSE. Build the Go relay from the v0.4.0 tag. |
| Python MCP SDK 2.4.0 (checkout) | [Client](docs/interceptors.md#python-sdk-client) to stop transmission or [server](docs/interceptors.md#python-sdk-server) to protect the tool for every caller. |
| MCP tool service, kagent or Agent Substrate | [Service wrappers, network policy examples and Envoy processor](integration/agent-egress.md) |
| Teams evaluating adoption | [Pilot evidence and rollback](docs/rollout.md) · [Coverage, alternatives and gaps](docs/scope.md) · [Threat model](docs/threat-model.md) · [Benchmark scorecard](benchmarks/SCORECARD.md) · [Security policy](SECURITY.md) |

For agents running on Kubernetes, see [kagent and Agent Substrate](integration/agent-egress.md). Use the platform to restrict destinations and apply the rules at the egress gateway, the MCP service and the model service.

The gateway examples below use configuration files from this repository. Run them from the repository root.

### Run the standalone gateway

For an existing gateway, set distinct `STREAMREDACT_CLIENT_TOKEN` and `STREAMREDACT_UPSTREAM_TOKEN` secrets. Clients use the exact configured model, the client token and base URL `http://127.0.0.1:8787/v1`. The example policy contains synthetic patterns.

```sh
python -m pip install 'streamredact[gateway]==0.4.0'
# Choose one backend.
streamredact-gateway --gateway bifrost --base-url http://127.0.0.1:8080 --model openai/gpt-4o-mini --policy integration/gateway-policy.json
streamredact-gateway --gateway litellm --base-url http://127.0.0.1:4000 --model demo --policy integration/gateway-policy.json
```

The default is Chat Completions. Choose `--protocol responses` or `--protocol anthropic` for a dedicated [text and function route](docs/protocols.md). Use the [private Python hooks](docs/private-hooks.md) to rewrite a body or veto a request after inspection. Restrict bypass routes and follow the [credential, verification and rollout guide](integration/gateways.md). [Admission measurements](benchmarks/admission.md) separate work before the first upstream call from the extra HTTP round trip. [Agent session results](benchmarks/agent-sessions.md) show which protected examples slipped through and which safe inputs were blocked.

## Project goals

The goal is a small, embeddable inspection engine that a coding agent, an MCP service and a gateway can use with the same private policy. Check a tool argument before execution and a tool result before it becomes model context. The host keeps control of dispatch. Measure false alarms and misses alongside time and memory on that exact path.

- **Protect both sides of a tool call.** Check which arguments an agent is about to send to a tool and which results it is about to send to a model. Put the check before each outbound action. A gateway sees the transcript when the agent submits it. The runtime controls whether a tool actually runs.
- **Keep source code local.** Build an index from operator-selected references. Check file reads, diffs and tool output locally, and return minimal evidence. Measure detection on copied excerpts, common boilerplate and modified code.
- **Inspect data as it arrives.** Keep a bounded amount of input per active field. Splitting the same bytes differently must produce the same rule and byte range. A final hit lets the caller stop reading early.
- **Run the same policy in Rust and Python.** Applications own their rules and can keep them private. The Rust core works directly on field bytes. Python callers can reuse it inside an existing callback. LiteLLM is the first integration where we test whether a blocked request reaches a provider.
- **Make the cost of enforcement measurable.** Track throughput, latency, CPU per field and peak process memory as input length, rule complexity and concurrency change. Measure the Rust scan, Python call, gateway hook and HTTP round trip separately so an adopter can budget for the path they use.

## Out of scope

Operators own identity management, routing, policy authoring and the decision to release or retain a request. The standalone proxy authenticates one client credential and uses a fixed credential per approved origin. An optional Chat quality rule can select one preconfigured alternate. Migrating an organization's proprietary callbacks, operating a hosted inspection service and certifying regulatory compliance are outside this project. A clear scan means that the configured rules found no match in the inspected field.

The host controls tool permissions, sandboxing, destination policy and network access. StreamRedact only sees data passed to it. General prompt-injection detection, semantic code equivalence, arbitrary response transforms, images and audio are outside the current scope.

## Try a coding agent locally

Use the Python 3.10+ environment from the quickstart, or install the published wheel in a fresh virtual environment.

```sh
python -m pip install --only-binary=:all: 'streamredact==0.4.0'
```

The example runs locally. A list records which tool calls would run. Only the allowed call should reach it. No proxy, provider credentials or network service are needed after installation.

```python
from streamredact_native import CodeIndex, Scanner
from streamredact_adapter.agent import AgentPolicy

reference = b"def estimate_quota(units):\n    return units * 137 + 1234567"
policy = AgentPolicy(
    Scanner([r"\bDEMO-[0-9]{6}\b"], []),
    code_index=CodeIndex([reference], width=48),
)
calls = []

def dispatch(name, arguments):
    try:
        if policy.inspect_tool_call(name, arguments):
            return
    except ValueError:
        return
    calls.append(name)  # Recording sink for this demo.

dispatch("upload", r'{"key":"DEMO-\u003123456"}')
dispatch("upload", "{")
assert calls == []
dispatch("read_file", '{"path":"README.md"}')
assert calls == ["read_file"]
print("Dispatched:", *calls)
assert not policy.inspect_tool_result("All tests passed.")
assert policy.inspect_tool_result("def estimate_quota(units):\n\treturn units*137+1234567")
```

A match returns `True`. Stop before invoking the tool or appending the result. Reject unsupported input on `ValueError`. Check the final serialized arguments after any rewrite. For a long file, feed bytes through `CodeIndex.scan().push()` on a single session and call `finish()` before forwarding. See the [Python examples](bindings/python/README.md#guard-a-tool-call-and-its-result) and [gateway configuration](integration/README.md#coding-agent-transcripts).

### Protect an excerpt in Rust

Use the project from the [Cargo quickstart](CRATE.md#try-it-in-a-new-project) with the published `streamredact` crate. Replace `src/main.rs` with this example and run `cargo run`. A successful run exits silently.

```rust
use streamredact::CodeIndex;

fn main() -> Result<(), streamredact::PolicyError> {
    let file = b"def estimate_quota(units):\n    return units * 137 + 1234567";
    let index = CodeIndex::compile(&[file], 48)?;
    let mut result = index.scan();
    result.push(b"def estimate_quota(units):\n\treturn ");
    result.push(b"units*137+1234567");
    assert_eq!(result.finish().unwrap().rule, 0);
    Ok(())
}
```

The index compares contiguous windows after removing ASCII whitespace, including whitespace inside comments and string literals. It verifies candidate fingerprints against the normalized source held in memory. A match reports the source index and original byte range. Common imports can match multiple projects. Renames, other edits and excerpts shorter than the chosen width can evade detection. Select distinctive references and evaluate the width against your own allowed and restricted samples.

## Use Rust

From a checkout with Rust 1.85+, run `cargo run --locked --example quickstart`. The [program](examples/quickstart.rs) replaces an ID split across reads and prints `ticket [ID] closed`. A [regression test](tests/quickstart.rs) keeps the crate page and executable in sync.

To try concurrent streams, run `cargo run --locked --release --example redact_streams`. It shares one policy across 1,000 streams on eight threads.

For a whole-field verdict, use the scanner below. Add `streamredact = "0.4.0"` to your dependencies.

```rust
use streamredact::{Hit, Policy};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let policy = Policy::compile(
        &[r"\bDEMO-[0-9]{6}\b"],
        &[("account", "transfer", 12)],
    )?;
    let mut field = policy.scan();
    field.push(b"demo-");
    field.push(b"123456!");
    assert_eq!(field.finish(), Some(Hit { rule: 0, start: 0, end: 11 }));
    Ok(())
}
```

`push` can return a final hit early. Call `finish` at end of input before allowing the field. A hit reports the earliest start and the exclusive end in bytes from the start of that field. If multiple rules start at the same offset, declaration order decides the result. Regex rules precede proximity rules. Chunk boundaries do not affect the result.

## Policy limits

[Precision controls](docs/precision.md) add checksum validation for selected regexes, token windows for consistent renames and bounded combinations of recent signals. These features are available in the development build and disabled by default.

| Property | Behavior |
| --- | --- |
| Input | Arbitrary bytes, including invalid UTF-8. The scanner stages up to 16 KiB of input per active field. |
| Regex | Case-insensitive ASCII by default. Patterns must consume 1 to 1,024 bytes. The supported assertions are ASCII word boundaries and their negation. |
| Keyword pair | Two whole ASCII words in either order. The gap counts intervening bytes, including punctuation and newlines. |
| Policy | Up to 128 rules. Each regex source can contain at most 4,096 bytes. Unsupported expressions fail at policy construction. |

The development `CodeIndex` accepts 32–1,024 non-whitespace bytes per window (Python default 64) and at most 1 MiB of raw reference files in total. Each file must supply at least one window. The table uses up to 16 MiB plus normalized source storage and slice descriptors. Each scan stores one window and its offsets.

## Use with LiteLLM

Install `python -m pip install 'streamredact[litellm]==0.4.0'`. Follow the [gateway guide](integration/gateways.md#litellm-on-every-route) for unified rules with LiteLLM 1.113.0. The [strict upload ingress](integration/README.md#inspect-chat-completions-during-upload) handles Chat Completions only. Blocked requests send zero provider bytes. A blocked reply has already reached the gateway from the provider.

## Performance and verification

The [peer comparison](benchmarks/peers/README.md) evaluates the same synthetic fields through Rust and local HTTP. It includes a precompiled RegexSet baseline, Siphon, Patronus Ark Core and Pipelock. Use the shared controls for timing comparisons and the separate coverage test to see which inputs each policy missed. Results include costly near matches and false alarms.

[The benchmark scorecard](benchmarks/SCORECARD.md) separates field scans, Python overhead, callback cost, source matching and a full HTTP hop. On a local synthetic 64 KiB workload with one client, the development proxy raised median round-trip latency from 0.655 to 1.448 ms and reduced throughput from 1,420 to 668 requests/s. This measures an extra process and HTTP hop in front of a mock. Prefer an in-process check where that cost matters. The raw data include p95, p99, concurrency, CPU and memory where available.

On an Apple M2, scanning a synthetic 1 MiB log with a mixed policy took 3.45 ms in Go with WASM and 0.13 ms with native Rust. See the [field benchmark](benchmarks/go-native.md) for details. In a [paired Chat JSON benchmark](benchmarks/go-json.md), borrowing plain strings and numbers reduced native inspection of a 1 MiB tool result from 1.80 ms to 0.68 ms. A newline-heavy result took 2.54 ms with the new reader.

For Go applications, [direct SDK inspection](docs/go-sdk.md) avoids an intermediate JSON body for common Bifrost and kagent requests. See the [SDK benchmark](benchmarks/go-sdk.md) for costs including validation and serialization.

The [agent benchmark](benchmarks/results/README.md#coding-agent-file-reads) compares code detection with exact matching and measures the incremental cost of checking clean tool results.

The original hook benchmark uses a single live LiteLLM worker with randomized no-op, per-rule and combined-matcher arms. For 64 KiB of synthetic text with no keyword candidates and 64 rules, median incremental hook time was 475 µs with per-rule scans and 19 µs with a combined search. Both backends use Rust. Candidate density and proximity distance affect the result.

Rust 1.85 or newer is required for the core. Run `cargo test --locked --release -p streamredact` for byte-boundary and rule-priority checks. The repository includes the [benchmark commands](benchmarks/README.md) and [raw measurements](benchmarks/results/README.md), including the cost of Python `push()` at different chunk sizes.

## Feature acceptance

**Every new or changed feature must include a documented usage scenario and a passing automated test derived from that scenario, in the same change.** Put the scenario in this README or the relevant feature guide. Describe who calls the feature, the input and policy, and the outcome the caller can observe. Link the scenario to its test. A feature is complete when someone else can reproduce that outcome through the supported API or integration.

| Usage scenario | Expected outcome | Executable test |
| --- | --- | --- |
| A developer verifies the downloaded [offline demo](docs/stream-lab.md#verify-a-saved-copy) with the release SHA256SUMS file. | Only the matching page passes. Ambiguous HTML entries, duplicated files and malformed lines fail. | [Node download tests](examples/stream-lab/download.test.mjs) |
| A payment tool receives international contact or account details. | Opt in to `pii-global` or `finance`, with one checksum check for shared card rules. | [Rule limits](docs/presets.md#pii-global) · [Split tests](tests/presets.rs) · [Python](integration/test_presets.py) |
| A team replays labeled tool calls, results and Chat inputs before enabling a policy. | The CLI emits counts and mismatched line numbers, exits 1 for a mismatch and rejects invalid rows with exit 2. | [Pilot](docs/pilot.md) · [Installed CLI tests](integration/test_evaluate.py) |
| A tool returns a long token before a renamed code excerpt or a protected ID. | Skip only verified word bytes. Retain the delimiter, rule and original byte offsets across reads. | [All delimiter bytes](tests/renames.rs) · [Go and Bifrost timings](benchmarks/bifrost-responses.md#long-identifier-cost) |
| A coding agent streams a large public file, then sends a protected excerpt split across two reads. | The scanner skips only regions that cannot match. Exact and renamed code retain the same verdict, rule and original byte range across reads. | [Differential tests](tests/fast_paths.rs) · [Load and allocation measurements](benchmarks/embedding.md) |
| A Go worker already holds a complete field larger than 64 KiB (checkout). | A noncancelable scan borrows up to 16 MiB in one native call. Cancelable scans retain block checks. Both preserve the first rule and byte offsets. | [Boundary and cancellation tests](bindings/go/native_cgo_test.go) · [Timings](benchmarks/go-native.md#complete-native-fields) |
| An operator budgets CPU and memory for a Chat policy. | Verify each decision in a fresh process per condition and report CPU, peak RSS and wall-time percentiles. | [30 cases](benchmarks/policy-cost.md) · [Runner](benchmarks/policy_cost.py) |
| A native Go caller supplies one field of at most 64 KiB. | One call returns the same rule family and byte offsets as a split scan. A cancelled call never authorizes release. | [Field tests](bindings/go/native_cgo_test.go) · [256-byte timings](benchmarks/bifrost-text.md#short-field-follow-up) |
| A Bifrost tool returns a large UTF-8 field with a late match (checkout). | Keep unchanged spans intact, recheck the final marker and deny malformed UTF-8 or a new match. | [Go span tests](bindings/go/json_stream_cgo_test.go) · [Bifrost residual checks](bindings/go/bifrost/mcp_test.go) · [Measurements](benchmarks/bifrost-text.md#borrowed-input-and-late-matches) |
| A Go agent already has decoded tool text (checkout). | Mask directly in Rust. Preserve UTF-8, match the JSON root transformation and withhold partial text on error. | [Native API](docs/go-native.md#mask-decoded-text) · [Tests](bindings/go/json_stream_cgo_test.go) · [Bifrost benchmark](benchmarks/bifrost-text.md) |
| A Bifrost SDK caller wants only safe MCP tool text (checkout). | Block or mask protected output after execution, discard the raw result, and keep the request guard active. | [Result modes](docs/go-wasm.md#bifrost-mcp-text-results) · [Chat and Responses](bindings/go/bifrost/mcp_test.go) |
| A Bifrost Go client executes a Chat or Responses MCP tool (checkout). | Block protected arguments before the tool server receives any request bytes. A near miss invokes the tool once. | [Registration](docs/go-wasm.md#bifrost-mcp-tool-execution) · [Live MCP test](bindings/go/bifrost/mcp_test.go) |
| A Go gRPC client sends unary calls or a message stream. | A denied unary adds zero server calls. Check each stream message separately in both directions. | [gRPC guide](docs/grpc.md) · [Loopback tests](integration/grpc/guard_test.go) |
| A Go gateway inspects a large JSON object inside tool output (checkout). | A rule matching only the decoded key or value still blocks delivery. Invalid JSON fragments still receive the raw text scan. | [Provider test](bindings/go/bifrost/responses_test.go) · [Differential tests](bindings/go/internal/inspect/container_test.go) · [Measurements](benchmarks/bifrost-responses.md#embedded-json-across-text-blocks) |
| A Bifrost Responses client sends split `input_text` message or tool output blocks (checkout). | Inspect each part, the concatenation and the OpenAI newline-joined tool output. A split match stops before dispatch. A near miss reaches the provider once. | [Supported shapes](docs/go-wasm.md#opt-into-responses-in-a-development-checkout) · [Live provider checks](bindings/go/bifrost/responses_test.go) |
| A Bifrost Go client forwards a large Responses function output. | Direct inspection matches serialized field order and verdicts. Requests outside the projection budget still undergo inspection. | [Parity and load](bindings/go/bifrost/responses_test.go) · [Measurements](benchmarks/bifrost-responses.md) |
| A Bifrost Go client opts into Responses with a function history (checkout). | Ordinary and streamed clean requests arrive once. Denied requests add zero provider calls or body bytes even with a fallback configured. | [Registration](docs/go-wasm.md#opt-into-responses-in-a-development-checkout) · [Live core test](bindings/go/bifrost/responses_test.go) |
| A Bifrost or kagent Go client sends a large file, an escaped tool result or metadata that triggers a rule. | The SDK view visits the same ordered fields as serialized JSON. Unsupported shapes use the original serializer. A failed check never dispatches. | [Bifrost](bindings/go/bifrost/fields_test.go) · [kagent](bindings/go/kagent/fields_test.go) · [Workload and costs](benchmarks/go-sdk.md) |
| A Go agent inspects a 1 MiB tool result and JSON-encoded arguments before model dispatch. | Plain strings and number lexemes borrow the input on the fast path. Escaped names, duplicate keys, nested IDs and late hits have the same verdict on the compatibility reader. | [JSON scenarios and fuzz seeds](bindings/go/json_test.go) · [Storage check](bindings/go/internal/inspect/json_borrow_test.go) · [Paired costs](benchmarks/go-json.md) |
| A Go agent links Rust directly and reuses input buffers across reads. | Native and WASM verdicts and spans agree. A cancelled field cannot affect the next one. Blocked Bifrost and kagent requests add zero bytes. A build without native support refuses `NewNative`. | [Native build and live checks](scripts/check-go-native.sh) · [Ownership and parity tests](bindings/go/native_cgo_test.go) · [Installation](docs/go-native.md) |
| A Go or JavaScript agent scans split fields. Bifrost or kagent sends a tool transcript. | Decisions and byte ranges agree with native Rust. Clean Chat requests arrive once. Denied ordinary and streaming calls add zero provider bytes. | [Go and WASM scenarios](scripts/check-go-wasm.sh) · [Setup and cost](docs/go-wasm.md) |
| A file reader returns a card-shaped order ID, consistently renamed code or pieces of a protected combination. | Allow the invalid checksum. A valid test number, renamed snippet or complete group adds zero provider calls and body bytes. | [Usage](docs/precision.md) · [Installed API](integration/test_precision.py) · [Live proxy](integration/test_agent_wire.py) |
| A Collector exports structured logs to a third party. | Stop the entire batch on a late match or mask nested values before the exporter. | [Go processor](integration/collector/README.md) · [Factory test](integration/collector/processor_test.go) |
| A build log repeats thousands of near misses for fixed-format IDs. | Return the same earliest rule and byte range as the reference on every tested split. Track latency, CPU, memory and throughput. | [Oracle](tests/precision.rs) · [Measurements](benchmarks/peers/precision.md) |
| A Rust gateway pushes a 1 MiB field or appends it after a partial read (checkout). | Scan complete windows in place and keep only unsettled bytes between calls. Split identifiers and dense near misses retain the reference rule and offsets. | [Window tests](src/lib.rs) · [Identifier parity](tests/precision.rs) · [Paired results](benchmarks/peers/windows.md) |
| A gateway loads 128 fixed-layout ID rules. | Preserve first-rule priority and reject invalid patterns. Compare process peak RSS against the previous build and RegexSet. | [Policy construction](benchmarks/peers/fields.md#building-fixed-layout-id-policies) · [Reference tests](tests/precision.rs) |
| A gateway operator compares native decisions on 1 KiB and 1 MiB fields. | Score the same labels and show lower, equal and higher latencies separately by size. Reject missing trials and mismatched inputs. | [Shared-policy comparison](benchmarks/peers/fields.md) · [Checks](benchmarks/peers/test_peers.py) |
| A team chooses between an embedded scan and an HTTP service before sending tool output. | Check 62 shared controls, reject incomplete measurements and report all misses and false alarms. Verify which request triggers a denial in 28 split sessions. | [Acceptance tests](benchmarks/peers/test_peers.py) · [Live scanner CI](.github/workflows/peer-comparison.yml) |
| A Korean assistant receives legacy inputs, obfuscated tool data and low-quality translations. | Mask the fictional account, reject ambiguous or sensitive requests before provider egress, and test output checks, bounded fallback and one audit outcome in a separate host. | [Usage guide](integration/financial-assistant.md) · [Scenario tests](integration/test_finance_hooks.py) · [Live LiteLLM](integration/test_gateway.py) |
| A Rust tool rewrites a label before returning a field. | An unchanged field stays borrowed. A replacement that matches the policy or protected index, exceeds limits or fails a private check cannot be released. | [Rust hook scenarios](tests/hooks.rs) |
| A team installs a separate PyO3 policy and enables it before LiteLLM or Bifrost. | The mock receives the masked result. A newly introduced match or native veto adds zero provider bytes. A clean retry succeeds. | [Installed extension](integration/optional/test_native_hook.py) · [LiteLLM](integration/test_gateway.py) · [Bifrost](integration/optional/bifrost_runtime.py) |
| A team uses a private rewrite to rename or mask a field, then checks permissions asynchronously. | Only the inspected snapshot is sent. Invalid rewrites, vetoes, failing checks and pending checks on disconnect add no upstream requests. | [Private hook cases](integration/test_gateway_protocols.py) · [Cancellation](integration/test_gateway_transport.py) |
| An agent sends Responses or Messages tool history as JSON or SSE requests. | Clean requests reach a mock provider. Escaped arguments and final-chunk matches add zero provider connections and bytes through both gateways. | [LiteLLM](integration/test_gateway_litellm_protocols.py) · [Bifrost](integration/optional/bifrost_runtime.py) · [Formats](integration/test_protocols.py) |
| An agent reviews files, a diff and test output in one session. | Measure protected turns missed and clean turns blocked. Keep counts of repeated exposure, denied dispatches and downstream bytes. | [Session tests](benchmarks/test_agent_sessions.py) · [Results](benchmarks/agent-sessions.md) |
| A coding agent sends a small tool call or a 1 MiB JSON argument to LiteLLM. Keys, raw JSON and decoded values can each match. | Clean calls reach the mock once. A final literal or escaped identifier adds zero provider connections and bytes on regular and streaming calls. | [Wire test](integration/test_agent_wire.py) · [Same-runner before/after benchmark](benchmarks/litellm/README.md#tool-argument-profiling) |
| An operator points the authenticated front proxy at LiteLLM or Bifrost and sends a tool transcript. | Clean JSON and SSE calls pass. Escaped arguments and late matches add zero provider bytes. The LiteLLM hook can recheck trusted rewrites using the same policy file. | [LiteLLM CLI](integration/test_gateway.py) · [Bifrost HTTP](integration/optional/bifrost_runtime.py) |
| A client stalls an upload, disconnects from SSE or receives a backend redirect. | A stalled upload times out before a send. A disconnect releases capacity. Redirects and upstream cookies stay local. | [Transport tests](integration/test_gateway_transport.py) |
| An agent puts an identifier in a function schema as a number or a string. | Both representations trigger the same configured pattern. A nearby number stays clear. | [Agent rules](integration/test_agent.py) |
| A contributor changes runtime behavior without its test or guide, or changes a saved measurement. | Automated review flags missing evidence in the diff. Stale benchmark tables fail CI. | [Review rules](scripts/test_review_changes.py) · [Scorecard tests](benchmarks/test_scorecard.py) |
| A kagent Actor can reach its whole model origin. It sends a clean transcript, a last-chunk secret or a routing override. | Clean Chat Completions reach the configured model. The last-chunk denial adds zero provider bytes. Alternate paths, models and routing hints never select another backend. | [Model guard](integration/test_kagent.py) · [Go client replay](integration/optional/check_kagent.py) |
| Two clients share a stateful MCP relay. | Each client sees only its own masked result. DELETE closes the correct session. ContextForge blocks prohibited arguments before dispatch. | [SDK sessions](integration/optional/test_mcp_session.py) · [Live ContextForge](integration/optional/test_contextforge_live.py) · [Concurrent calls](bindings/go/mcprelay/session_test.go) |
| Operators rotate a standalone gateway policy during traffic. | Keep the last valid policy on error, pin in-flight decisions and export bounded OTLP metrics. | [Operations](integration/gateways.md#live-policy-updates-and-metrics) · [Tests](integration/optional/test_operations.py) |
| A Kubernetes operator routes Chat through NGINX. | Reject unmatched routes, retain the last good policy and check provider bytes after restart and credential rotation. | [NGINX wiring](integration/kind/README.md) · [Cluster test](integration/kind/run.sh) |
| A relay sends a final JSON body after all rewrites. | Reject an escaped ID or invalid tail before connecting. Mask only the chosen field and preserve untouched bytes. | [HTTP example](examples/egress.py) · [Loopback tests](integration/optional/test_egress.py) |
| A finance agent submits a payment or exports a research note. | Block changed terms, absent clearance and restricted data before dispatch. Mask card receipts and withhold inconsistent results. | [Control matrix](docs/finance.md) · [Loopback tests](integration/optional/test_finance.py) |
| An experimental MCP interceptor host receives a prohibited tool call followed by a text result. | Only the allowed call reaches the dispatch sink. All three copies in the result are masked. | [Host integration](docs/interceptors.md) · [Tests](integration/optional/test_interceptors.py) |
| A tool response starts with a protected ID or contains a JSON array. | Scan the replacement for remaining matches, retain its audit rule and deny protected escaped values inside arrays. | [Interceptor tests](integration/optional/test_interceptors.py) · [Field timings](benchmarks/mcp/README.md#when-the-first-token-is-masked) |
| A tool returns mixed-case IDs with bounded decimal suffixes. | Mask matching IDs while preserving invalid lengths, word boundaries and unconfigured prefixes. | [Reference parity](tests/redact.rs) · [18 tool field cases](benchmarks/mcp/README.md#bounded-decimal-identifiers) |
| Envoy authorizes a complete JSON request before routing. | Reject late matches, partial input and unavailable authorization without dispatch. | [ext_authz](integration/extauthz/README.md) · [Container test](integration/extauthz/test_live.py) |
| An operator submits malformed inline or file rules. | Reject scalar regex lists and overly deep JSON. Keep the working guard and limit repeated recompilation. | [Rules](integration/test_presets.py) · [Reload](integration/optional/test_operations.py) |
| A log tool returns thousands of fixed-width IDs in one response. | Overlapping hits share one marker and adjacent hits keep separate markers across chunk boundaries. | [Rust reference parity](tests/redact.rs) · [CPEX measurements](benchmarks/mcp/README.md#fixed-width-marker-replacement) |
| A standalone FastMCP 3 server forwards queries to HTTP. | A denied call opens zero target connections. A near miss posts once. Clients get masked result copies or a generic error. | [Demo](examples/mcp/fastmcp_demo.py) · [Client and target test](integration/optional/test_fastmcp.py) |
| A ContextForge tool carries a nested JSON document as text. | A late escaped match denies the request or withholds the response. A near miss preserves the original text. Audit events retain the first matching rule. | [Live gateway](integration/optional/test_contextforge_live.py) · [CPEX](integration/optional/test_contextforge.py) · [Audit tests](integration/optional/test_interceptors.py) · [Measurements](benchmarks/mcp/README.md#embedded-json-in-tool-fields) |
| An MCP gateway masks a complete decoded field (checkout). | Preserve overlapping groups and adjacent markers without copying through a stream buffer. Deny partial UTF-8 and residual matches before release. | [Borrowed field parity](tests/redact.rs) · [MCP host](integration/optional/test_interceptors.py) · [Timings](benchmarks/mcp/README.md#borrowed-mcp-fields) |
| A ContextForge operator shares a plugin across workers. | Complete fields agree with incremental scans and overlapping replacements through 1 MiB. Check masked output and denial on every timed call. | [Parity tests](integration/optional/test_interceptors.py) · [Concurrent CPEX hooks](benchmarks/mcp/README.md#concurrent-decoded-result-hooks) |
| A LiteLLM app discovers an MCP tool and forwards its output to Chat (checkout). | Withhold incomplete or restricted catalogs. Reject ambiguous arguments before any tool POST. Send only masked content to the local provider. | [Client guide](docs/interceptors.md#litellm-mcp-client) · [Full loop test](integration/optional/test_litellm_clients.py) |
| A Responses turn offers several MCP calls (checkout). | Dispatch just the authorized name and call ID after completion. Withhold ambiguous calls and send masked output to the next model turn. | [Responses guide](docs/interceptors.md#openai-responses-and-mcp) · [Loopback tests](integration/optional/test_litellm_clients.py) · [Routing benchmark](benchmarks/litellm/README.md#responses-call-selection) |
| An Anthropic Messages client selects a direct MCP tool (checkout). | Require a terminal tool turn, inspect a private copy of the decoded input, and send only masked results to the next turn. | [Messages guide](docs/interceptors.md#anthropic-messages-and-mcp) · [Loopback tests](integration/optional/test_litellm_clients.py) · [Copy costs](benchmarks/litellm/README.md#messages-input-copies) |
| The Messages SDK splits a large tool input into JSON deltas (checkout). | Verify the deltas against the final input and withhold malformed or conflicting calls before MCP dispatch. | [Event tests](integration/optional/test_litellm_clients.py) · [72 stream cases](benchmarks/litellm/README.md#messages-stream-validation) |
| Four workers check short MCP arguments or reject a long request early. | Keep real word boundaries at the 256-byte cut and preserve decoded inspection across the 32 KiB handoff. | [Latency trials](benchmarks/litellm/README.md#concurrent-tool-arguments) · [SDK tests](integration/optional/test_litellm_clients.py) |
| A LiteLLM client forwards long JSON tool arguments with mixed Unicode escapes (checkout). | Preserve characters across 256 KiB cuts. Decode and check nested keys, embedded JSON and numbers before a single dispatch. | [Client tests](integration/optional/test_litellm_clients.py) · [Unicode measurements](benchmarks/litellm/README.md#irregular-unicode-tool-arguments) |
| A tool sends repeated escaped records with a final sensitive value (checkout). | Preserve every clean record and deny a restricted or malformed suffix before execution. | [Client tests](integration/optional/test_litellm_clients.py) · [Escaped records](benchmarks/litellm/README.md#repeated-escaped-records) |
| A LiteLLM tool includes nested options beside a long note (checkout). | Keep repeated names in separate objects, reject duplicate decoded keys within one object and stop restricted nested fields before dispatch. | [Client tests](integration/optional/test_litellm_clients.py) · [Nested options](benchmarks/litellm/README.md#nested-tool-options) |
| A LiteLLM tool mixes a large note with a numeric weight (checkout). | Preserve signed zero and Python rounding. Reject malformed numbers, overflow and protected decoded numbers before dispatch. | [Client tests](integration/optional/test_litellm_clients.py) · [Decimal comparison](benchmarks/litellm/README.md#decimal-tool-arguments) |
| A LiteLLM client sends large escaped MCP arguments (checkout). | Preserve strings, integer counts, boolean flags, nulls and key order. Deny duplicate keys and restricted fields before dispatch. | [Argument tests](integration/optional/test_litellm_clients.py) · [52 measured cases](benchmarks/litellm/README.md#mixed-mcp-arguments) |
| An MCP tool call carries escaped secrets near the start of a large note (checkout). | Reject a confirmed match before dispatch. Preserve word boundaries, audit rule order and full validation on misses. | [Loopback and audit tests](integration/optional/test_litellm_clients.py) · [60 cases](benchmarks/litellm/README.md#early-denial-of-escaped-mcp-arguments) |
| An MCP argument begins with repeated JSON escapes (checkout). | Preserve each decoded character and reject restricted or invalid tails before any tool POST. | [HTTP test](integration/optional/test_litellm_clients.py) · [Decoder measurements](benchmarks/litellm/README.md#repeated-json-escapes) |
| LiteLLM renders two MCP text blocks with a space (checkout). | Check the same rendering before forwarding. A protected pair sends zero provider bytes. A near miss arrives once. | [Separator configuration](docs/interceptors.md#match-the-hosts-separator) · [LiteLLM formatter and Responses proxy](integration/optional/test_litellm_clients.py) |
| An MCP host concatenates multiple text blocks without separators (checkout). | With joined checks enabled, deny a protected value split across blocks, including escapes in joined JSON. Keep safe blocks separate. | [Configuration](docs/interceptors.md#joined-text-blocks) · [SDK](integration/optional/test_mcp_client.py) · [CPEX](integration/optional/test_contextforge.py) |
| A Go MCP host runs the working group's chain around a remote tool (checkout). | Missing validation and protected arguments send zero POSTs to the target. A missing mutation withholds output after one execution. | [Host example](integration/optional/interceptorhost/dispatch.go) · [HTTP scenarios](docs/interceptors.md#go-interceptor-client) |
| A Go interceptor client connects to the Python policy service (checkout). | Discover both hooks and decode typed validation and mutation results through Streamable HTTP. | [Go wire format](docs/interceptors.md#go-interceptor-client) · [Independent SDK probe](integration/optional/interceptorhost/main.go) |
| A trusted MCP host checks calls through a separate policy service. | Discover both draft hooks over HTTP. Send zero denied calls to the target and return only masked results. | [SDK extension](docs/interceptors.md#python-sdk-extension) · [Two-service test](integration/optional/test_mcp_client.py) |
| An MCP service accepts calls from clients without middleware. | Forbidden arguments never invoke the tool. Mask successful text, structured content and metadata. Suppress error details. | [Server demo](docs/interceptors.md#python-sdk-server) · [SDK tests](integration/optional/test_mcp_client.py) |
| A Python MCP client guards concurrent calls without running a separate proxy. | Denied calls add zero HTTP POSTs and body bytes. Clean and masked replies reach the correct caller. | [SDK middleware](docs/interceptors.md#python-sdk-client) · [Live HTTP test](integration/optional/test_mcp_client.py) |
| A gateway handles a prohibited query, then a safe query with sensitive results. | The relay sends zero upstream bytes for the denied call. An allowed request arrives unchanged. The reply masks selected text and structured fields or fails closed. | [CPEX](integration/optional/test_contextforge.py) · [Go HTTP](bindings/go/mcprelay/relay_test.go) · [Standalone](examples/mcp/smoke.py) |
| A coding agent calls an MCP file reader with a prohibited argument, requests a restricted file, then retries a safe read. | The first call never executes. The second returns a fixed tool error without the excerpt. The third succeeds in the same session. | [Guard scenarios](integration/test_mcp_guard.py) · [Live tools](integration/test_mcp_wire.py) · [Go client](integration/optional/kagent_client.go) |
| A Substrate egress gateway sends a path and headers with an authenticated Actor identity. | Clean traffic continues unchanged. A header match, encoded secret, forged identity or scanner failure gets a fixed 403. | [mTLS gRPC tests](integration/optional/test_substrate.py) |
| A platform operator selects the two guarded services in kagent or on a standalone Actor. | The sample references resolve to the intended services and the standalone policy includes only their exact HTTPS names. | [Pinned upstream schema checks](scripts/check_agent_contracts.py) |
| An agent tries to create a file with a restricted name. | Pi, Claude Code and Codex create the safe marker. The denied marker stays absent. Pi also blocks a restricted read. | [Real CLI tests](integration/optional/test_agent_clis.py) · [Malformed events and MCP arguments](integration/test_tool_hook.py) |
| A coding agent splits an identifier or several risk signals over turns. | Deny the completing field. Isolate tenants, reject gaps and expired history, and replay only identical retries. | [Native parity](tests/turns.rs) · [Host and gateway](integration/test_turns.py) |
| A gateway receives either complete LF events or fragmented SSE. | All packetizations preserve safe text and withhold an unsafe prefix. CI measures latency, throughput, CPU and peak RSS. | [Framing tests](integration/test_output_guard.py) · [Benchmark](benchmarks/agent-runtime.md) |
| A local Pi agent reads a file and submits the tool result. | A public fixture reaches the next model turn. A protected result stops the second request. | [Pi CLI and mock servers](integration/optional/test_pi.py) |
| An agent splits an obfuscated phrase across user text parts. | Exact rules still apply. Opt-in comparison catches split Hangul, full-width digits and invisible separators without modifying the original. | [Rust](tests/normalization.rs) · [Python](integration/test_unicode_policy.py) |
| A text client receives a secret in the final SSE delta or a translation that violates a style rule. | A privacy denial releases no prefix and never retries. A quality miss can retry once with the same body, separate credentials and per-origin cooldown. | [Chat response tests](integration/test_output_guard.py) · [Live LiteLLM](integration/test_gateway.py) · [Pi walkthrough](integration/local-agents.md) |
| A coding agent passes escaped JSON arguments to a remote tool, then considers the returned file for the next model request. | Matching or malformed arguments prevent dispatch. A matching result stays out of model context. Clean calls and results pass. | [Runtime checks](integration/test_agent.py) |
| A proxy masks ticket IDs in JSON message content. | A split escaped ID is replaced. Other fields, number spellings and escapes stay byte-identical. Invalid or truncated input fails and may leave partial output. | [JSON stream tests](tests/json_stream.rs) · [Rust example](docs/json-stream.md) |
| A support engineer shares a screenshot and a call recording. | The six-digit ID is covered, the seven-digit control remains visible and only the padded time interval is silenced. | [PNG and WAV tests](integration/optional/test_media.py) · [Run the optional media suite](examples/media/README.md) |
| A developer indexes a protected function locally and a tool returns an excerpt with different indentation. | Every split reports the same source and original byte range. Different source files and separate tool results never join. | [Rust](tests/code.rs) · [Python](integration/test_code.py) |
| A Chat Completions agent submits a tool definition, previous arguments and a file result. The last byte completes a protected excerpt. | Clean transcripts arrive intact. A match in a schema, argument or result adds zero provider bytes. A later rewrite is checked again. | [Live agent proxy](integration/test_agent_wire.py) · [YAML](integration/test_litellm_config.py) · [Ambiguous bodies](integration/test_ingress_asgi.py) |
| A Rust service receives a demo identifier split between two buffers, or the near miss `DEMO-123456x`. | Every split of the identifier gives the same rule and byte range. The near miss stays clear. | [`every_single_split_and_bytewise_agree`](tests/chunks.rs) |
| A policy specifies the words `account` and `transfer` with a three-byte gap. The field contains `transfer / account` in reverse order or the near miss `accounting transfer`. | The reversed pair matches bytes `[0, 18)`. A word embedded in `accounting` stays clear. | [`every_single_split_and_bytewise_agree`](tests/chunks.rs) |
| Several rules can match near a scanner-window boundary. | The earliest start wins, then declaration order. The combined matcher and reference matcher return the same rule and offsets. | [`combined_matcher_preserves_reference_rule_order_and_offsets`](tests/chunks.rs) |
| An operator loads a policy containing `a+`, which has no finite maximum match width. | Policy compilation returns an error before the scanner accepts traffic. | [`invalid_streaming_rules_are_rejected`](tests/chunks.rs) |
| A Python caller scans a field in a batch or feeds the same chunks as they arrive. One chunk contains `prefix demo-` and the next contains `123456!`. | Both paths return `(0, 7, 18)`. Independent fields start their offsets at zero. | [`test_pinned_hits_across_chunks_and_byte_offsets` and `test_interleaved_sessions_own_policy_and_offsets`](integration/test_stream.py) |
| A LiteLLM operator inspects flat string arguments with the native scanner (checkout). | The first matching rule agrees with independent name, raw JSON and decoded field scans, including escapes across scan windows. Complex arguments retain full validation. | [Parity](integration/test_agent.py) · [Callback timing](benchmarks/litellm/README.md#native-tool-argument-checks) · [Window timings](benchmarks/litellm/README.md#borrowed-argument-windows) |
| A model proposes a function call through LiteLLM Chat, Messages or Responses (checkout). | With block or mask enabled, a forbidden argument with a split JSON escape withholds the name and both fragments. A clean stream reconstructs the expected arguments and ends normally. | [Verify tool replies](integration/gateways.md#verify-tool-replies) |
| A LiteLLM operator combines protected source code and regex masking. | Mask all 32,768 matches in allowed input. Appending protected code blocks the entire call with zero provider bytes. | [Live test](integration/optional/test_dense_masking.py) · [Mixed policy timing](benchmarks/litellm/README.md#mixed-code-and-regex-policies) |
| A gateway masks fixed-width IDs with optional ASCII word boundaries (checkout). | Respect each boundary, preserve rule order and return the same markers for dense fields. | [All neighboring bytes](tests/precision.rs) · [Installed hook](integration/optional/test_dense_masking.py) · [Measurements](benchmarks/litellm/README.md#fixed-width-identifiers) |
| A LiteLLM guardrail receives decoded text (checkout). | Borrow plain ASCII for a request mask or blocking decision. Preserve byte offsets for Unicode, rule priority for protected code and the same named markers. | [Parity and live tests](integration/optional/test_dense_masking.py) · [Callback costs](benchmarks/litellm/README.md#decoded-text-callbacks) |
| A LiteLLM operator masks a dense field with named rules (checkout). | The provider sees all 32,768 expected markers and an intact near miss. The report cap never truncates masking. | [Live test](integration/optional/test_dense_masking.py) · [Timing](benchmarks/litellm/README.md#named-request-masking) |
| An OpenAI Python client reads a denied Responses stream through LiteLLM (checkout). | The SDK can finish without raising. The sync and async helpers reject the failed event before the caller acts on the result. | [Official Python clients](integration/gateways.md#official-python-clients) |
| A client sends tool output as plain text or as a list of text parts. | Block mode sends zero provider bytes. In mask mode the provider receives the surrounding text and a rule marker exactly once. | [Proxy body checks](integration/test_litellm_unified.py) |
| A tool returns escaped Korean text and emoji before a protected identifier. | A decoded match blocks before dispatch. A near miss passes on all three LiteLLM routes with streaming on or off. | [Proxy checks](integration/test_litellm_unified.py) · [Unicode benchmark](benchmarks/litellm/README.md#unicode-tool-fields) |
| A tool returns a JSON array of text blocks or a nested object with integer metadata. | Repeated keys in separate blocks are valid. Duplicate keys in one object and protected text in the last block stop dispatch with zero provider bytes. | [Live proxy](integration/test_litellm_unified.py) · [Reference checks](integration/test_agent.py) · [Nested benchmark](benchmarks/litellm/README.md#nested-tool-results) |
| Multiple Python threads inspect short JSON tool fields. | A UTF-8 name and argument or a result at 255, 256 and 257 bytes gives the same verdict on a match and a near miss. | [Threshold test](integration/test_agent.py) · [Thread benchmark](benchmarks/litellm/README.md#concurrent-tool-fields) |
| A tool returns JSON containing hundreds of escaped tabs and newlines. | The decoded keys and values agree with Python. A protected value at the end blocks before dispatch and the near miss passes. | [Decoder parity](integration/test_agent.py) · [Live proxy](integration/test_litellm_unified.py) · [Escape benchmark](benchmarks/litellm/README.md#dense-json-escapes) |
| A client replays JSON tool results with or without user text through LiteLLM Chat, Responses or Messages (checkout). | Decoded matches and duplicate keys block even in mask mode with zero provider bytes. A near miss reaches the mock once. | [Live proxy](integration/test_litellm_unified.py) · [Result benchmark](benchmarks/litellm/README.md#tool-result-history) |
| Fluent Bit or a stock Collector sends a JSON log batch. | Forward masked strings only and reject unsupported encodings. | [Configs](integration/logs/README.md) · [Live exporters](integration/logs/test_containers.py) |
| A gateway maintainer compares Chat, Responses and Messages tool dispatch. | The report rejects missing, duplicate or misclassified cases and shows throughput and tail regressions separately. | [Reproduce the matrix](benchmarks/litellm/README.md#compare-mcp-dispatch) · [Tests](benchmarks/litellm/test_mcp_matrix.py) |
| A client replays function arguments through LiteLLM Chat, Responses or Messages (checkout). | A near miss reaches the provider once. An escaped protected value or nested key adds zero provider connections and bytes with streaming on or off. | [Live proxy](integration/test_litellm_unified.py) |
| A LiteLLM operator enables the pre-call guardrail. A client sends clean text, a configured regex or proximity match, or an unsupported multipart message. | Clean text returns HTTP 200 and makes one mock provider POST. Each denied request returns HTTP 400 and makes zero POSTs. | [`check_requests` in the live proxy verifier](integration/verify_wheel.py) |
| A client sends an escaped Chat Completions message one byte at a time, or divides the same UTF-8 at other boundaries. | Native decisions agree with the decoded Python policy. Ambiguous envelopes use that policy before admission. | [Decoder parity](integration/test_chat_decoder.py) and [fallback and replay](integration/test_ingress_asgi.py) |
| A client pauses halfway through a restricted identifier at the end of a long upload, then completes it or disconnects. A trusted rewrite can also add or remove that identifier. | The late hit and disconnect deliver zero body bytes to the provider. A clean control reaches it. A rewrite gets a fresh decision on the serialized result. | [Live LiteLLM and provider-byte tests](integration/test_chat_ingress.py) |
| Eight clients upload 1 MiB Chat Completions requests. Seven are clean and the final client's match ends in its last chunk. | The clean requests reach the provider. Completing the blocked upload adds zero connections and zero provider body bytes at each tested spool threshold. | [Concurrent provider-byte test](integration/test_chat_ingress.py) · [Spool boundary test](integration/test_ingress_asgi.py) |
| Envoy needs to mask a buffered reply as well as block a request. | Reject incomplete input and withhold responses that still match after masking. | [ext_proc](integration/envoy/README.md) · [Live HTTP](integration/envoy/test_live.py) |
| A gateway loads a named policy once at startup from the same YAML as its pre-call hook. | Custom rules agree on hit and near miss. A missing, ambiguous or inactive policy raises a configuration error. | [Config tests](integration/test_litellm_config.py) |
| A client exceeds the configured body cap in its final chunk, or arrives while the last upload slot is occupied. | The gateway returns HTTP 413 or 429 with zero provider body bytes. A later allowed request reaches the provider after the slot releases. | [Admission and cleanup tests](integration/test_ingress_asgi.py) · [Live byte counts](integration/test_chat_ingress.py) |

For new detectors, include a positive example and a plausible near miss. For a streaming change, vary the chunk split. For an enforcement change, assert the downstream side effect. A performance claim also needs a reproducible workload and a comparison using the same inputs. Record the scenario, test name, command and observed result when submitting or reviewing a change.

Add new cases to a suite run by the command below, or extend the command to include the new suite. The [GitHub Actions workflow](.github/workflows/scenarios.yml) runs it on pull requests and on pushes to `main`. Reviewers check that each test actually exercises the documented scenario.

To run it locally, put Rust and Python 3.12 on your PATH. Set `STREAMREDACT_TEST_PYTHON` to select a Python 3.12 executable at a different path. The runner installs the local Python package in a temporary environment and starts loopback MCP, LiteLLM, mock provider and mTLS gRPC services. OpenSSL generates ephemeral test certificates. Set `STREAMREDACT_TEST_KAGENT=1` for the optional Go client replay. See the [verification guide](integration/agent-egress.md#reproduce-the-checks) for the separate schema check.

```sh
./scripts/check-scenarios.sh
```

## Continuous verification

[Linux 0.4.0 endurance results and raw counters](benchmarks/results/0.4.0/README.md) cover one hour of Rust inspection and 30 minutes each of ASGI saturation and LiteLLM requests. The loopback provider received 3,604 allowed requests and zero bytes from 3,604 denied requests.

[Go and WebAssembly](.github/workflows/go-wasm.yml) compares the compiled scanner against native Rust in Go and Node. It reports scan time and Go allocations, exercises Bifrost and kagent Go clients against loopback providers and retains private [WASM](docs/go-wasm.md) and [native Go](docs/go-native.md) bundles for 30 days. The native jobs test cgo on Linux and macOS and exercise both backends in one binary.

[Feature scenarios](.github/workflows/scenarios.yml) run on PRs and pushes to main. They exercise installed packages, both gateways, the kagent Go client, MCP and the Substrate mTLS protocol. A separate job runs Rust formatting, Clippy, Python lint and benchmark consistency checks. A small synthetic HTTP run reports timing in the CI summary. Delivery invariants are mandatory. Timing on shared runners is informational.

[Automatic review](docs/review.md) annotates missing scenario evidence, likely secrets and risky workflow additions. It uses read-only access and deterministic rules. Semantic correctness still requires human review. Changes to package sources on main also trigger [macOS and Linux wheel builds](.github/workflows/candidate-wheels.yml), with Python 3.10 and 3.12 installation checks and private artifacts retained for 30 days.

## Roadmap

### Current priorities for agent deployments

1. **P0 · baseline, implemented.** [Synthetic comparison and CI](benchmarks/peers/README.md) cover field classification, session splits and resource costs. Keep these fixtures public-safe. Operators should replay representative private traces locally before adopting a policy.
2. **P1 · precision and cost, included in 0.4.0.** [Opt-in checksum checks, renamed code and recent signal groups](docs/precision.md) run through installed bindings and live gateway scenarios. The [paired measurements](benchmarks/peers/precision.md) cover near misses, session memory and extra code inspection cost. Test representative private traces before enforcing these controls.
3. **P2 · Go and WebAssembly, development preview.** [Embed a field scanner](docs/go-wasm.md) in Go or JavaScript. Go applications with a C toolchain can [link Rust directly](docs/go-native.md). Bifrost and kagent Go clients can inspect text and tools before dispatch. CI checks byte ranges, limits and failure handling. Session tracking and normalization remain outside this ABI.
4. **P3 · first-run experience and every LiteLLM route, in 0.2.0.** [Built-in presets](docs/presets.md), the `streamredact scan` command and [`StreamRedactGuardrail`](integration/gateways.md#litellm-on-every-route) for Chat, Messages and Responses with streams held until the verdict. Live proxy tests, [randomized properties](tests/properties.rs) and fuzz targets run in CI.
5. **0.4.0 operations.** [Reload unsigned policies and export OTLP metrics](integration/gateways.md#live-policy-updates-and-metrics). Test [global PII and finance rules](docs/presets.md#pii-global) with labeled examples. Measure [CPU, p99 and memory](benchmarks/policy-cost.md) for your workload.
6. **0.4.0 source integrations.** Choose an [Envoy authorization filter](integration/extauthz/README.md) to gate dispatch or [buffered external processing](integration/envoy/README.md) to inspect complete requests and mask supported replies. For telemetry, choose a [custom Collector processor](integration/collector/README.md) or the [loopback JSON forwarder](integration/logs/README.md). The [gRPC interceptors](docs/grpc.md) decide per message.
7. **Next.** Validate multi-replica policy convergence and real deployment traces. Propose the guardrail for upstream LiteLLM documentation.

### Phase status

Phases 1 through 3 are in version 0.2.0. Phase 4 is a development preview for coding agents. Its first release gate is a reproducible agent run with clean, blocked and unsupported tool inputs on both supported platforms. Phase 5 includes single-Pod Kind tests with NGINX and a loopback provider. Multi-replica rollouts and production traffic remain unverified. See the table for later experiments.

| Phase and status | Use case | Completion evidence |
| --- | --- | --- |
| **1. Single-field inspection · released** | A Rust service or Python callback checks a field for bounded patterns and nearby words. A LiteLLM operator enables the same rules before provider egress. | The original stream-dlp Rust `0.1.1` and Python `0.1.2` packages install from public registries. Split-match tests pass and the installed PyPI adapter has demonstrated one provider call on allow and zero on deny. |
| **2. Incremental Python API · released** | A Python producer feeds one field to `push()` as bytes arrive and calls `finish()` before allowing it. | [PyPI 0.1.3](https://pypi.org/project/stream-dlp/0.1.3/) passed seven streaming API tests on both macOS arm64 and Linux x86_64. Each live LiteLLM proxy forwarded the allowed request once and made zero provider POSTs for all five denied requests. [Verification run](https://github.com/anencore94/streamredact/actions/runs/44346823090) |
| **3. Streaming Chat Completions · released** | An ASGI gateway scans decoded message content during upload and releases allowed bytes to LiteLLM. | Chunk and escape parity, final-text rewrites, last-chunk denial and the clean control run against a live proxy. [Use and verification](integration/README.md#inspect-chat-completions-during-upload) · [Latency and memory results](benchmarks/results/README.md#chat-completions-request-ingestion) |
| **4. Coding agent tools and protected code · development** | A runtime checks a tool dispatch and a file result. A gateway inspects a complete Chat Completions tool transcript. | [Executable scenarios](#feature-acceptance) cover direct checks and provider egress. [Labeled evaluation](benchmarks/results/README.md#coding-agent-file-reads) measures copied snippets, reformatting, boilerplate and renames. The [scripted session replay](benchmarks/agent-sessions.md) records false alarms and misses across file reads, diffs and tests. Evaluate representative private traces before rollout. |
| **5. Agent platforms and protocols · development** | A kagent file reader uses guarded model and MCP origins. An optional Substrate processor checks HTTP headers. A shared policy guards [LiteLLM and Bifrost](integration/gateways.md). | [Loopback and schema tests](integration/agent-egress.md) cover the Go model client, stateless MCP and the header hook. The [single-Pod test](integration/kind/README.md) checks loopback isolation, credential rotation, p95/p99 and RSS. Verify admission policies and network controls on your cluster. The [protocol preview](docs/protocols.md) covers text and tool histories in Responses and Anthropic Messages. [Private Rust hooks](docs/native-hooks.md) can rewrite and veto the complete body on all three routes. |
| **5b. Local agents and Chat replies · development** | A [Pi session](integration/local-agents.md) checks tool history or holds a text reply through the final SSE event. | Verify Pi file reads, normalized fields, privacy denials and bounded quality retries. Track [first output, CPU and peak memory](benchmarks/agent-runtime.md) and evaluate false positives on representative local workloads. |
| **6. Cross-turn signals · development** | A tool returns several short fragments that become sensitive together within one session. | [Bounded history and signal checks](integration/turns.md) cover retries, tenant isolation, expiry and capacity. [Full replay comparison](benchmarks/agent-runtime.md) measures retained input and session time. Test false positives and worker restarts before deployment. |
| **7. Selective escalation · research** | A local rule marks an ambiguous excerpt for the application's own heavier checker. | Compare against checking every field, include timeouts and verify the fallback with provider counts. Measure recall, escalation rate, tail latency and cost. |

## Migrating from stream-dlp 0.2.0

Install `streamredact==0.4.0` in a fresh environment. Switch Python imports from `stream_dlp` to `streamredact` and from `stream_dlp_adapter` to `streamredact_adapter`. Use the `streamredact`, `streamredact-gateway` and `streamredact-tool-hook` commands. Update LiteLLM class names from `StreamDlp` and `StreamDlpGuardrail` to `StreamRedact` and `StreamRedactGuardrail`. Change the default guardrail name to `streamredact` and the environment variable prefix to `STREAMREDACT_`. Keep existing `dlp_` policy keys. Recheck a permitted and a denied request before switching traffic.
