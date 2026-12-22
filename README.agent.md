# StreamRedact for coding agents

Use this guide when adding StreamRedact to an application. For a walkthrough see the [human README](README.md). For changes to this repository follow [AGENTS.md](AGENTS.md).

Use the [0.4.0 release wheel](README.md#quickstart) for new features. The PyPI examples below target 0.3.0. For 0.4.0 gateway deployments use [the operations guide](integration/gateways.md#live-policy-updates-and-metrics). Keep OTLP and Substrate in separate environments. Use [the tagged examples](README.md#feature-acceptance) for Envoy, NGINX, gRPC, Collector or Fluent Bit. Before selecting `pii-global` or `finance`, run positive and near-miss fixtures from [the preset guide](docs/presets.md).

First locate the [last trusted write](docs/egress.md). Check a typed request after
all edits or inspect the final uncompressed body before signing and sending.
For zero upstream bytes, stage the whole bounded request and dispatch only
after success. Run `python -I examples/egress.py` and
`python -I integration/optional/test_egress.py -v` from the checkout.
Check the receiver's bytes on every route, including retries and fallbacks.
Keep semantic authorization and tool execution checks in the host.

For [synthetic financial controls](docs/finance.md), install the checkout wheel and run
`python -I integration/optional/test_finance.py -v`. Keep screening decisions and
approval records outside model input. Never retry an uncertain payment automatically.

For an MCP gateway, use the [CPEX plugin or Go handler](docs/mcp-gateway.md) from this checkout. Run the [loopback smoke test](examples/mcp/smoke.py) before connecting a tool. Enable `-sessions` only for stateful upstreams and run `scripts/check-mcp-live.sh` against the native bundle. Preserve the full request gate and withhold partial replies.

For standalone FastMCP 3 foreground tools, install the checkout with
`python -m pip install './bindings/python[fastmcp]'` in a separate environment.
Run `python -I examples/mcp/fastmcp_demo.py` and
`python -I integration/optional/test_fastmcp.py`. See the
[server boundary](docs/interceptors.md#fastmcp-3-server) before deploying.
This extra pins MCP 1.30.0 and cannot share an interpreter with MCP 2.4.0.

For the Python MCP SDK 2.4.0 checkout integration, register
[`hooks.middleware`](docs/interceptors.md#python-sdk-client) on the client for
zero HTTP dispatch on denial. Register [`hooks.server_middleware`](docs/interceptors.md#python-sdk-server)
on the server to stop tool execution for unmodified clients. A server-only
check receives the request bytes. Test both placements with
`python -I integration/optional/test_mcp_client.py` after installing the
checkout, `mcp==2.4.0` and `uvicorn`.

For an application that calls LiteLLM's MCP client helpers, use the
[checkout adapter](docs/interceptors.md#litellm-mcp-client) with MCP 2.4.0.
Run `python -I examples/mcp/litellm_tools.py` in the installed environment.
For [Responses](docs/interceptors.md#openai-responses-and-mcp), call
`load_response_tools` for discovery and `call_response_tool` with the
completed turn, authorized `call_id` and `expected_name`. Never dispatch
a delta. For [Anthropic Messages](docs/interceptors.md#anthropic-messages-and-mcp),
use `load_message_tools`, consume SDK streams with `completed_tool_message`
or `completed_tool_message_async`, then pass the authorized `tool_use_id`
and `expected_name` to `call_message_tool`. Do not retry a failed tool result
or forward an unguarded catalog.

## Choose the output contract first

Place the filter where the application already has the field. Skip intermediate JSON encoding and parsing when the input is plain bytes or decoded text. Keep required protocol decoding and final serialization. [Compare filter placement](benchmarks/json-placement.md) before attributing a speedup to the matcher.

- **Delete or replace** matches in an independent byte field when earlier output may be released. Send only the bytes returned by the redactor.
- **Block** when a denied request must send zero provider bytes. Buffer the complete request within an application limit. Inspect every required field before opening the upstream connection. Deny on inspection error, missing required fields or overflow.
- If the caller has not specified whether partial output is acceptable, clarify before connecting a sink. Streaming output cannot be recalled.

For LiteLLM request masking, keep the default `block` action for dense fields on PyPI 0.2.1. Before enabling `mask`, run [the installed masker check](integration/gateways.md#check-the-installed-request-masker) with the proxy’s interpreter. Report the exit status alongside the version.

For a single JSON document in Rust, the [0.4.0 JSON plan](docs/json-stream.md) supports up to 128 compatible string paths with array wildcards. Use when_sibling_eq with an explicit per-object limit for a string sibling, or a whole-object hook for more complex conditions. Never use early output when a failed request must send zero bytes.

For [JSON, OCR and speech transcripts](docs/json-and-media.md), decode first, filter one logical text field across committed deltas, then serialize the output. Never forward raw media on the strength of a text-only check. For actual file exports, use the [optional PNG and WAV adapters](examples/media/README.md) and review the result locally.

## Verify locally

Use a fresh CPython 3.10+ virtual environment and synthetic data. Run the following snippets without network access after installation.

```sh
python -m pip install 'streamredact==0.3.0'
```

```python
from streamredact import Scanner

policy = Scanner([r"DEMO-[0-9]{6}\b"], [])
chunks = [b"ticket DEMO-12", b"3456 closed"]
redactor = policy.redactor()
out = b"".join(redactor.push(chunk) for chunk in chunks) + redactor.finish()
assert out == b"ticket  closed"
```

In the same interpreter, test the host's dispatch decision. Here the entire request is one plain byte field. The list stands in for the provider.

```python
sent = []

def dispatch(body):
    if policy.scan_chunks([body]) is None:
        sent.append(body)

dispatch(b"".join(chunks))
assert sent == []
dispatch(b"ticket DEMO-1234567 closed")
assert sent == [b"ticket DEMO-1234567 closed"]
```

## Integrate and report

1. Compile bounded patterns once. Matching ignores ASCII case by default. The final `\b` above excludes IDs followed by another word character.
2. Decode JSON, SSE or other framing first. Keep one redactor per logical field, including across deltas. Append each push result in order and finish exactly once. Re-encode before transport. To mark matches use `Redactor(patterns=patterns, replacement=b"[ID]")` from `streamredact`.
3. Never retry with the original bytes after a filter failure. Deletion can join fragments. Test the resulting payload against the downstream format.
4. Test every split point, an incomplete suffix at EOF, independent fields, an allowed control and a denied request against a recording sink. Report package version, mode, test commands and byte counts. Keep source values out of diagnostics.

See [runnable recipes](examples/streaming/recipes.py), [Rust integration](docs/stream-redaction.md) and [gateway boundaries](integration/gateways.md).

## Verify the published quickstarts

From a trusted checkout with the pinned wheel installed, run `python -I integration/optional/test_quickstarts.py`. This [test](integration/optional/test_quickstarts.py) executes the introductory Python blocks above and in the human and package guides. It also checks the CLI output and the five local recipes, including the number of dispatch calls and bytes. The local agent walkthrough must dispatch only `read_file`. To compile and run all three Rust examples against crates.io 0.4.0 in a temporary project, use `python -I integration/optional/test_rust_quickstarts.py`. Cargo needs the dependencies cached or registry access.
