# Inspect the last write before data leaves

Start at the function that hands a request to the transport. Walk back to
the last place an SDK, plugin or router can add text. Put the inspection
there. A policy that passed before a tool result was appended says nothing
about that result.

At an HTTP gateway this is an application-layer (L7) check. The Rust core
also accepts local streams and SDK fields. It needs no network listener.
It cannot read encrypted packets or stop traffic that bypasses the integration.

```text
agent → authorize tool → inspect arguments → tool
                                              │
agent ← validate masked result ← inspect reply ┘
  │
  └→ assemble model request → last rewrite → inspect → send to model
```

There are **two outbound requests** here. Blocking the model request cannot
undo a tool call. A server-side hook can stop execution after receiving the
request. A client-side gate can prevent sending it in the first place.

## Choose the boundary

| What you control | Insert here | What to pass onward |
| --- | --- | --- |
| [Log or exporter](#plain-bytes) | Between the reader and the next writer | Every returned fragment and the final tail |
| [HTTP relay](#prove-what-reaches-the-receiver) | After the final body rewrite, before compression or signing | Only the approved bytes, with updated framing |
| [MCP client or tool host](#mcp-tools) | Immediately before calling the tool and before exposing its result | Approved arguments and the checked, sanitized reply |
| [LiteLLM](#litellm) | Last trusted pre-call hook, plus a response hook where needed | The guarded request on every enabled route |
| [Bifrost or kagent](#go-clients) | Last SDK plugin or guarded model | The checked SDK object without a second JSON copy |

If an SDK serializes or adds fields after your hook, that hook only covers
the object it saw. For a claim about the final body, inspect that body too
or constrain and verify the serializer. Headers, query strings, URLs and
traces need independent controls.

## Prove what reaches the receiver

Start in the repository root with Python 3.12. This example
works with the published 0.3.0 wheel. It opens a loopback server on an
ephemeral port. No credentials or external services are needed at runtime.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install 'streamredact==0.3.0'
python -I examples/egress.py
python -I integration/optional/test_egress.py -v
```

Expected output from the [example](../examples/egress.py)

```text
block  0 connections, 0 requests, 0 body bytes
mask   {"cost":1.00, "note":"ticket [ID]"}
allow  {"cost":1.00, "note":"public"}
```

The demo accepts one UTF-8 JSON document from a trusted producer. Only
`$.note` is selected. Its value contains `DEMO\u002D123456`. A raw search
for a literal hyphen would miss it. The JSON adapter decodes that string
and preserves the original spelling of `1.00`.

To adapt the example, import `prepare` from a copy of `examples/egress.py`
in your application. Set the action in trusted route configuration.
For an existing synchronous HTTP client that accepts a bytes body, the
call site looks like this.

```python
from egress import prepare

def send_event(client, url, final_body):
    approved = prepare(final_body, action="block")
    return client.post(url, content=approved, headers={"Content-Type": "application/json"})
```

1. Limit the body **while reading** and enforce a decompressed size cap.
   The helper takes already bounded bytes and rejects more than 1 MiB.
   Decode transport framing and content encoding before inspecting.
2. Replace the example rule and selector with the paths in your schema.
   Compile the scanner once. The helper stages output in a private
   `BytesIO` and requires exactly one selected string. Reject malformed
   input, missing fields and every inspection error before calling the client.
3. Choose `block` to deny on any replacement or `mask` to send edited bytes.
   The JSON transform itself reports counts. The host makes the decision.
   Never send the original as a fallback. Avoid a client's `json=` argument
   when the approved value already contains encoded JSON.
4. Have the transport compute the length of the actual output. Drop stale
   digests and regenerate any signatures over the correct representation.
   Recompress as required and use an authenticated TLS connection. A relay
   without signing authority should reject a signed body it would need to edit.
5. Restrict destinations and redirects. Recheck any retry or fallback that
   changes the payload or destination. Record only the decision and counts.
   Verify bytes at a controlled receiver, including a late match and an
   invalid tail, as in the [tests](../integration/optional/test_egress.py).

For large bodies where partial output is acceptable, replace staging with
a bounded reader and a streaming sink. Without a hold, an error near EOF
can occur after the receiver has seen earlier bytes. The [Rust, Python
and Go JSON examples](json-stream.md) cover multiple selectors, wildcard
arrays and bounded sibling conditions. In Rust, start with this replay.

```sh
printf '%s\n' '{"messages":[{"content":"ticket DEMO\u002D123456"}],"cost":1.00}' |
  cargo run --locked --release --example json_stream
```

## Plain bytes

For logs, create one redactor per logical stream. Emit each returned
fragment in order. Finish once at the stream boundary. A read boundary
can land in the middle of a match.

```python
from streamredact import Scanner

policy = Scanner([r"DEMO-[0-9]{6}\b"])

def filter_log(chunks):
    redactor = policy.redactor(replacement=b"[ID]")
    for chunk in chunks:
        yield redactor.push(chunk)
    yield redactor.finish()

assert b"".join(filter_log([b"DEMO-12", b"3456"])) == b"[ID]"
```

Respect downstream backpressure. Do not share mutable stream state across
tenants or interleaved model choices. For SSE, parse events, feed decoded
text deltas in order and reframe the output. Keep tool argument deltas
separate until the complete call can be checked. See the [SSE example](stream-redaction.md#try-a-split-id-with-httpx-sse)
and [async whole-request gate](stream-redaction.md#block-before-async-dispatch).

## MCP tools

The host owns identity, permissions and approved transaction terms.
The [experimental interceptor adapter](interceptors.md) supplies a
non-mutating request validator and a response mutator. On send, finish
any argument edits before validation. On receive, check the expected
result shape before masking, then validate what the caller will consume.
Never return raw results on error.

For the Python SDK, install the checkout in a separate environment.
Building the checkout from source requires Rust and Cargo. Use a fresh
environment for each adapter below to avoid mixing SDK versions.
Register the guard last and leave caching off for this path.

```sh
python -m pip install ./bindings/python 'mcp==2.4.0' 'uvicorn==0.58.0'
python -I integration/optional/test_mcp_client.py -v
```

```python
from mcp import Client
from streamredact_adapter.interceptors import Interceptors

hooks = Interceptors([r"DEMO-[0-9]{6}"])

async def read_report(trusted_url, path):
    async with Client(trusted_url, middleware=[hooks.middleware]) as client:
        return await client.call_tool("read", {"path": path})
```

- **Tool server** — register `hooks.server_middleware` on [MCPServer](interceptors.md#python-sdk-server)
  to stop execution. Count handler invocations, since bytes already arrived.
- **MCP gateway** — register `tool_pre_invoke` and `tool_post_invoke`
  in [ContextForge](../examples/mcp/contextforge.yaml) with enforcement
  enabled. For a standalone HTTP hop, follow the [Go relay smoke test](mcp-gateway.md#run-the-standalone-relay).
- **Remote policy service** — it receives the inspected data. Keep it inside
  the trust boundary. Pin active, fail-closed hooks and check the actual
  [Go validation and mutation envelopes](interceptors.md#go-interceptor-client).
  For payments see the [approval and replay tests](finance.md).

## LiteLLM

Use a checkout build for tool histories. **The 0.3.0 unified hook can miss
escaped arguments or calls without accompanying text.** Keep untrusted
tool histories off that release. Verify the exact proxy version and route
before enabling enforcement.

```sh
python -m pip install './bindings/python[litellm]' 'litellm[proxy]==1.113.0'
python -Es integration/test_litellm_unified.py -v
```

Merge this entry into the proxy configuration and restart. Keep the
existing model routes, authentication and secrets separate.

```yaml
guardrails:
  - guardrail_name: streamredact
    litellm_params:
      guardrail: streamredact_adapter.litellm.StreamRedactGuardrail
      mode: [pre_call, post_call]
      default_on: true
      dlp_action: block
      dlp_patterns: ['DEMO-[0-9]{6}']
```

Run the [route checks](../integration/gateways.md#litellm-on-every-route)
with ordinary and streamed requests. An input denial must add zero provider
requests. A response denial protects the caller after provider dispatch.
Check every enabled model alias and fallback. For applications that invoke
MCP directly, wrap the actual call with [LiteLLMTools](interceptors.md#litellm-mcp-client)
before adding the response to history. A proxy hook cannot undo that call.

## Go clients

Construct one [native](go-native.md#build-from-source) or [WASM](go-wasm.md#use-the-go-scanner)
engine at startup. Treat constructor errors as fatal and close the engine
on shutdown. In Bifrost, append `&bifrostdlp.Plugin{Engine: engine}` to
`cfg.LLMPlugins` last. In kagent, pass `&guard.Model{Engine: engine, Next: next}`
to the agent and check errors while consuming the iterator. Keep unguarded
clients out of retry paths. See the [direct SDK examples](go-sdk.md) and
[separate MCP execution hooks](go-wasm.md#bifrost-mcp-tool-execution).
For existing JSON bytes, use [native Engine.RedactJSON](go-native.md#mask-a-json-stream).

## Limits

- **Coverage follows the data representation.** A field selector does not
  inspect siblings, recursively parse strings containing JSON or decode
  base64, images or audio. For untrusted messages enforce the schema and
  reject duplicate keys before an object decoder discards them. The JSON
  adapter visits each occurrence. A count alone cannot establish schema validity.
- **Rules are bounded.** See [policy limits](../README.md#policy-limits).
  Byte matches can cut a Unicode scalar. Use the JSON adapter for JSON text.
  Replacement or deletion can form a new prohibited sequence. Recheck final
  output if the policy requires that property.
- **Blocking costs buffering.** Budget for concurrent inputs, staged output
  and decoder state. The demo buffers both input and output. A streaming
  transform bounds working storage differently and cannot retract bytes.
- **Benchmark the actual boundary.** [JSON path masking](../benchmarks/json-stream/README.md)
  avoids a document round trip. [Direct SDK inspection](../benchmarks/go-sdk.md)
  avoids an extra serialization. Neither removes a required final encoding.
  Measure your request mix, tail latency, CPU, memory and false positives
  with the real writers and concurrency before setting a budget.
