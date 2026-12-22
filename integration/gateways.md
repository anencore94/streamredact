# Protect agent requests in LiteLLM and Bifrost

A coding agent reads a file, receives a tool result and sends a transcript to the model. The gateway should forward public text. A restricted tool argument or a match completed by the last upload chunk must add zero provider body bytes. To stop the original file read, place a [tool check](agent-egress.md#wrap-the-tool-service) before dispatch as well.

| Deployment | Choose it when | Enforcement point |
| --- | --- | --- |
| [Bifrost Go SDK](../docs/go-wasm.md#bifrost-go-client) | You build the Chat client and can register an in-process plugin. A checkout can also [enable Responses](../docs/go-wasm.md#opt-into-responses-in-a-development-checkout). | Last pre-LLM hook, before the provider call. |
| [LiteLLM pre-call hook](#litellm-in-process) | You can install Python packages in the gateway and want to avoid another HTTP hop. | After request parsing. Place the check after trusted rewrites. |
| [LiteLLM front proxy](#start-the-front-proxy) | You need a restricted client route and want to reject ambiguous JSON before LiteLLM parses it. | Before LiteLLM. Keep the hook for any later edits. |
| [Bifrost front proxy](#start-the-front-proxy) | You run the standard Bifrost HTTP binary and want to keep it unchanged. | Before Bifrost. Review any later plugins, context injection and routing separately. |

The Python examples use version `0.2.0`. Run commands from the repository root in an activated Python 3.10+ virtual environment with Rust installed, or replace the source path with the matching published wheel and extra. The public 0.1.3 package only supports the [earlier plain-text hook](README.md).

For Bifrost, pass either a [WASM engine](../docs/go-wasm.md) or a [native Rust engine](../docs/go-native.md#use-in-an-agent-or-gateway) to the same Go plugin. Set the constructor at startup and fail closed if it returns an error. The plugin automatically uses [direct field inspection](../docs/go-sdk.md) on supported Chat requests.

## One local policy

The supplied [gateway-policy.json](gateway-policy.json) is a synthetic test policy. Copy it to a trusted, read-only location and replace its rules for your environment.

```json
{
  "dlp_patterns": ["\\bDEMO-[0-9]{6}\\b"],
  "dlp_proximity": [["account", "transfer", 12]]
}
```

Add `"dlp_presets": ["secrets", "pii-kr"]` to include the [built-in rules](../docs/presets.md) after your own patterns. The [precision guide](../docs/precision.md) includes a complete JSON example for selected Luhn checks, renamed source and signal groups. The same file is accepted by the standalone gateway and LiteLLM hook.

The policy is always in agent mode. For Chat only, [cross-turn checks](turns.md) can combine user and tool messages in the submitted transcript with `dlp_cross_turn: true`. Omitted families are disabled. You can add `"dlp_code_files": ["/srv/policy/protected.py"]` and `"dlp_code_width": 64` to index distinctive source windows locally. The index accepts at most 1 MiB of reference input and widths of 32–1024 non-whitespace bytes. Empty policies, unknown or duplicate keys, unsupported rules and unreadable files stop initialization. Restart instances to change policy unless you enable [live updates](#live-policy-updates-and-metrics). Do not distribute protected source files to the agent.

## LiteLLM in process

Install in the proxy's Python environment. The [custom guardrail interface](https://docs.litellm.ai/docs/proxy/guardrails/custom_guardrail) supports rejecting requests before the model call.

```sh
python -m pip install './bindings/python[litellm]' 'litellm[proxy]==1.113.0'
```

In the proxy configuration, add the following entry to `guardrails`. Replace the absolute path with the file visible to the proxy process. Do not mix `dlp_policy_file` with inline `dlp_*` settings. Keep your existing `model_list`, provider keys and authentication settings.

```yaml
guardrails:
  - guardrail_name: streamredact
    litellm_params:
      guardrail: streamredact_adapter.litellm.StreamRedact
      mode: pre_call
      default_on: true
      dlp_policy_file: /srv/policy/gateway-policy.json
```

Restart the gateway. Run the allow and deny checks below against its normal base URL and a scoped LiteLLM key. Check startup logs and provider counts. Some LiteLLM configurations can skip a guardrail that failed to load. This hook only accepts the `acompletion` call type. Isolate unrelated APIs from this configuration. The hook sees the parsed object, so duplicate outer keys discarded by a previous parser are invisible. [Live callback scenarios](test_agent_wire.py) cover a trusted callback adding blocked text.

## LiteLLM on every route

When the application concatenates adjacent tool results, set `dlp_join_tool_results: true` directly under `litellm_params`. Default is false. The guardrail uses the original request structure. It groups adjacent Chat tool messages, Responses function outputs or Anthropic tool results within a single user message. Intervening items break a group. Matching groups block even in mask mode because the match may span several source fields. The check requires text results, has no cross-request state and does not join unrelated extracted texts. The [live controls](test_litellm_unified.py) verify denial and a clean near miss with and without streaming.

`StreamRedactGuardrail` implements LiteLLM's unified `apply_guardrail` interface. LiteLLM extracts the text and tool calls from Chat Completions, Anthropic Messages (`/v1/messages`) and Responses requests and replies, including streamed replies, and the guardrail checks them with the same named rules. Use it when clients reach LiteLLM through more than one API. Keep `StreamRedact` when a Chat agent transcript must be rejected for unsupported fields or checked across turns.

**Tool histories on 0.3.0.** The unified hook can miss JSON-escaped matches and calls without accompanying text. Exclude untrusted tool histories until you verify the checkout fix with [the proxy suite](test_litellm_unified.py) against your LiteLLM version.

**Checkout behavior with LiteLLM 1.113.0.** Leave `scan_tool_calls_as_text` enabled (default) and use `pre_call` to stop dispatch. The hook checks function names, serialized arguments when available and decoded object fields, including nested keys. It also inspects Responses function calls in the original input. It rejects malformed JSON, duplicate keys in serialized arguments and non-object arguments. Already parsed objects have lost duplicate keys and original escape spellings. A tool match blocks even in mask mode. Test custom tool formats before rollout.

For plain tool output or text parts in request history, the hook can replace protected text with a rule marker. When a text field contains JSON, the hook also checks decoded keys and values in JSON objects, arrays and quoted strings. Decoded matches and duplicate keys block even in mask mode. With result joining enabled, it also checks JSON reconstructed across adjacent results. Invalid JSON syntax stays on the plain text path so compiler output and source snippets still work. The hook does not recursively parse JSON embedded inside decoded strings. The [live proxy suite](test_litellm_unified.py) checks all three routes with streaming on and off.

```yaml
guardrails:
  - guardrail_name: streamredact
    litellm_params:
      guardrail: streamredact_adapter.litellm.StreamRedactGuardrail
      mode: [pre_call, post_call]
      default_on: true
      dlp_presets: [secrets, pii-kr]
      dlp_patterns: ['\bPROJECT-ORION\b']
      # dlp_action: mask   # redact request matches instead of rejecting them
```

| Behavior | Detail |
| --- | --- |
| Denial | HTTP 400 with `Request matched DLP policy (<rule>)` or `Response matched DLP policy (<rule>)`. The rule name is reported; matched bytes are not. |
| Streams | Chunks are withheld until the end-of-stream verdict (`streaming_buffer_until_moderated: true`). Releasing chunks first would send a value split across two chunks before it could be judged. Set it to `false` in `guardrail_config` only if partial release is acceptable. |
| `dlp_action: mask` | Request matches become `[REDACTED:<rule>]` and the request continues. Replies, code-reference matches and tool-call arguments are still blocked, because LiteLLM drops rewrites of streamed text. |
| Logging | LiteLLM records the guardrail verdict in its standard guardrail logging, so spend logs and callbacks show `allow`, `mask` or the denial. |

### Check the installed request masker

The published StreamRedact 0.2.1 adapter can leave matches beyond the first 1,000 in a field unchanged. Use `dlp_action: block` when a field could exceed that limit. Upgrade to 0.2.2 to mask all matches. The CLI still reports at most 1,000 findings per file.

From a trusted checkout, use the Python interpreter that runs your proxy. This [offline check](../scripts/check-request-mask.py) uses synthetic text and the installed `NamedRules.mask` implementation. It needs no LiteLLM installation, provider or credentials.

```sh
python -I scripts/check-request-mask.py
```

| Exit | Meaning |
| --- | --- |
| 0 | All 1,001 matches became the expected markers and a seven-digit near miss survived. |
| 1 | The output or the recorded rule names differed. Keep blocking. |
| 2 | The check could not run. Verify the interpreter and installation before using masking. |

This checks one field locally. Verify the configured route and provider separately. The [live test](optional/test_dense_masking.py) checks the forwarded body and confirms a protected code reference stops dispatch.

The [live proxy tests](test_litellm_unified.py) count accepted connections, body bytes and complete POSTs at a loopback provider. They check all three client routes, plus a Chat function call with a 1 MiB argument. For streamed replies the mock splits a synthetic protected value across two SSE events. The client checks the denial and both halves of the value. A clean control reconstructs the text from deltas and checks the terminal event for the client protocol.

### LiteLLM calls an MCP server

If the application owns tool dispatch, use the [MCP client adapter](../docs/interceptors.md#litellm-mcp-client)
to check the discovered OpenAI schemas, reject a function call before
the tool HTTP request and mask the result before the next completion.
The model proxy and the tool server are separate destinations. Keep the
provider guard enabled on the model route.

### Official Python clients

An HTTP success and a clean end of iteration can still mean **denied**.
In the [loopback SDK tests](optional/test_litellm_clients.py), LiteLLM emits
a single `response.failed` event for a blocked streaming Responses reply.
The OpenAI Python SDK yields that event without raising. Wait for the
complete result before showing text or executing a proposed tool.

```python
from streamredact_adapter.responses import completed_response

# client is an OpenAI client pointed at the guarded LiteLLM proxy.
with client.responses.create(model="demo", input="lookup", stream=True) as events:
    response = completed_response(events)
print(response.output_text)
```

With AsyncOpenAI, use `async with await client.responses.create(...)` and
`await completed_response_async(events)` from the same module. Treat
`ResponseNotCompleted`, SDK errors and interruptions as failures. Avoid
automatic replay, since the provider may already have processed the request.
These checkout helpers discard deltas and require one final successful
completion. Keep the guardrail enabled for content inspection and validate
tool arguments and permissions separately.

With the checkout wheel and LiteLLM proxy installed, run from the repository root:

```sh
python -m pip install 'openai==3.74.1' 'anthropic==2.23.0'
LITELLM_LOCAL_MODEL_COST_MAP=True python -I integration/optional/test_litellm_clients.py -v
```

The suite exercises Chat Completions, Responses and Anthropic Messages with
streaming on and off. A denied encoded input opens zero provider connections.
A masked input retains a near miss. A denied reply costs one provider call
and exposes neither private text nor tool fragments. All traffic stays local.

### Verify tool replies

Run the following from a development checkout in an isolated Python 3.12
environment. The suite starts its own LiteLLM proxy and synthetic provider
on loopback. It needs no provider credentials.

```sh
python -m pip install './bindings/python[litellm]' 'litellm[proxy]==1.113.0'
python -E -s integration/test_litellm_unified.py -v
```

The tool cases exercise Chat, Messages and Responses clients with both
`block` and `mask`, with and without streaming. The Messages client uses
LiteLLM's translation to the OpenAI-compatible mock. The test splits a
Unicode escape **inside** the JSON argument across two provider events.
A clean reply must preserve the function name, decoded arguments and
terminal event. A denied reply must expose neither the name nor either
fragment's test marker.

Configure both `pre_call` and `post_call`. On request denial the mock
records zero additional connections, bytes and POSTs. On reply denial the
provider has already received the request. Clients should check for
stream errors even when the initial HTTP status is 200. Keep tool execution
behind a successful, complete verdict.

The installed-wheel scenarios run with LiteLLM 1.113.0. The checkout Python route job also runs this suite with the gateway benchmark's pinned version. Its `unified.json` artifact records the cost of `apply_guardrail` on extracted 32 B, 64 KiB and 1 MiB string arguments for permitted and denied calls. See the [workload](../benchmarks/litellm/unified.py).

## Start the front proxy

Install the standalone service. This path has no LiteLLM dependency.

```sh
python -m pip install './bindings/python[gateway]'
export STREAMREDACT_CLIENT_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

Supply `STREAMREDACT_UPSTREAM_TOKEN` through your secret manager. Use a different, scoped gateway credential. Keep both values out of command-line arguments. For local testing, start one of the following in this shell.

**LiteLLM** uses a model alias configured in the proxy and its scoped bearer key.

```sh
streamredact-gateway --gateway litellm --base-url http://127.0.0.1:4000 \
  --model demo --policy integration/gateway-policy.json --port 8787
```

**Bifrost** uses its [unified endpoint](https://docs.getbifrost.ai/quickstart/gateway/setting-up) and a [virtual key](https://docs.getbifrost.ai/features/governance/virtual-keys) with access to the selected model. Enable virtual key enforcement on inference. The front proxy sends the operator's key in `x-bf-vk`.

```sh
streamredact-gateway --gateway bifrost --base-url http://127.0.0.1:8080 \
  --model openai/gpt-4o-mini --policy integration/gateway-policy.json --port 8787
```

Use an origin without a path. The service appends the selected protocol path. Non-loopback upstreams require HTTPS. This design works with an unmodified Bifrost HTTP transport. Bifrost marks its [WASM plugin interface](https://docs.getbifrost.ai/plugins/writing-wasm-plugin) deprecated.

## Choose a protocol

The front proxy serves one exact POST route per process. The in-process LiteLLM adapter and kagent Chat wrapper still handle Chat Completions only. Use distinct listeners for multiple protocols. The [supported fields](../docs/protocols.md) cover self-contained text and client function history. Persisted context references, files and images are rejected.

| CLI option | Client route | Client authentication | LiteLLM upstream | Bifrost upstream |
|---|---|---|---|---|
| `--protocol chat` (default) | `/v1/chat/completions` | Bearer token | `/v1/chat/completions` | `/v1/chat/completions` |
| `--protocol responses` | `/v1/responses` | Bearer token | `/v1/responses` | `/v1/responses` |
| `--protocol anthropic` | `/v1/messages` | `x-api-key` and `anthropic-version: 2023-06-01` | `/v1/messages` | `/anthropic/v1/messages` |

For example, point two listeners at a LiteLLM instance with aliases `demo` and `claude-demo`. Start each service in a separate terminal with its credentials set. For Bifrost change the gateway and origin and use the configured provider-qualified model in both the command and request.

```sh
streamredact-gateway --gateway litellm --base-url http://127.0.0.1:4000 --protocol responses \
  --model demo --policy integration/gateway-policy.json --port 8788
streamredact-gateway --gateway litellm --base-url http://127.0.0.1:4000 --protocol anthropic \
  --model claude-demo --policy integration/gateway-policy.json --port 8789
```

```sh
curl -sS http://127.0.0.1:8788/v1/responses -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $STREAMREDACT_CLIENT_TOKEN" \
  --data '{"model":"demo","input":"Read README","store":false}'
curl -sS http://127.0.0.1:8789/v1/messages -H 'Content-Type: application/json' \
  -H "x-api-key: $STREAMREDACT_CLIENT_TOKEN" -H 'anthropic-version: 2023-06-01' \
  --data '{"model":"claude-demo","max_tokens":128,"messages":[{"role":"user","content":"Read README"}]}'
```

Replace `Read README` with `DEMO-123456` to verify a 400 and no additional upstream bytes. A team that needs private field mapping, redaction or an async approval check can use [Python hooks](../docs/private-hooks.md) on any of the three routes.

Use [a private Rust extension](../docs/native-hooks.md) for synchronous byte transforms and final vetoes. Install it separately and pass `native_hook` to the Python factory. Existing Python hooks can run alongside it.

## Configure and verify a Chat client

Set the client's OpenAI-compatible base URL to `http://127.0.0.1:8787/v1`, its API key to the **client** token, and its model to the exact configured value. For the shell check, make the same client token available to the caller. Use an isolated test deployment. An allowed request to a real model may incur charges. The automated checks below use loopback mocks and no external provider.

```sh
MODEL=demo  # Use openai/gpt-4o-mini for the Bifrost example.
for text in 'public README' 'DEMO-123456'; do
  curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:8787/v1/chat/completions \
    -H "Authorization: Bearer $STREAMREDACT_CLIENT_TOKEN" -H 'Content-Type: application/json' \
    --data "{\"model\":\"$MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"$text\"}]}"
done
```

Expect HTTP 200 followed by 400. Confirm one allowed request at the model endpoint and no new provider request for the denied input. A status code alone does not prove zero egress. Check the same pair with `stream: true` and the agent's real tool transcript before rollout.

## Operating limits and failure behavior

- Only the exact POST route is served. The model is pinned. Alternate paths, queries, unexpected top-level fields, client routing overrides, malformed or duplicate JSON and non-text messages are rejected. Input is UTF-8 JSON. No compressed requests. Successful JSON and SSE responses pass through by default. See [Pi and Chat output checks](local-agents.md) for plain user text parts, comparison normalization and optional buffered response inspection.
- One instance represents one policy, client token, model and a fixed key per origin. Only an explicit Chat quality policy can enable a second origin. Use separate instances for independent tenant budgets or use the in-process hook. The proxy discards inbound headers before building the upstream request, never follows redirects and omits upstream cookies and error bodies.
- The default bind address is loopback. For a service listener, terminate TLS and enforce access controls at a trusted ingress. Restrict direct gateway and provider egress. A client able to reach the backend directly can bypass this service. Disable body logging and handle sensitive traces at every hop.
- Defaults are `--max-body-bytes 4194304`, `--max-in-flight 8` and `--upload-timeout 30` in seconds. The absolute deadline covers receiving the upload. Streaming requests retain a slot until completion, disconnect or the 120-second absolute deadline. By default seven of eight slots can stream. Tune `--max-streams` and `--stream-timeout` for longer outputs. Excess streams receive 429. See [stream limits](../docs/rollout.md#reserve-capacity-for-short-requests). The upstream connect/pool timeout is 5 seconds and read/write inactivity timeout is 120 seconds. The dedicated proxy buffers the body in RAM. Decoded JSON, reserialization and concurrent requests can consume several times the wire size. [Measure admission](../benchmarks/admission.md) before raising limits.
- A missing or wrong client token returns 401. Policy matches and unsupported inputs return 400, a stalled upload 408, excess bytes 413, an unsupported content type 415 and full capacity 429. Upstream 4xx responses retain the status with a generic message. Redirects, unavailable backends and non-JSON/non-SSE success responses return 502. Upstream timeouts before response headers return 504. Mid-stream failures end the stream. Never retry a denial against an unguarded origin.

## Try an application scenario

The [Korean financial assistant](financial-assistant.md) combines a legacy prompt rewrite, normalized Rust matching and a live LiteLLM test. Its separate translation host demonstrates how to treat an HTTP 200 with unacceptable content, preserve a trace across attempts and record a single final outcome.

## Repeat the checks without real keys

From the repository root, use a virtual environment with both extras. The standalone Bifrost test also works with the gateway extra alone. Its launcher downloads the official v2.9.0 binary and checks the pinned SHA-256 before starting a temporary instance. For a cached binary use `STREAMREDACT_BIFROST_BINARY`. The digest check still runs.

```sh
python -m pip install './bindings/python[litellm,gateway]' 'litellm[proxy]==1.113.0'
python -E -s integration/test_gateway.py -v
python -E -s integration/test_gateway_litellm_protocols.py -v
python -I integration/test_gateway_protocols.py -v
python -I integration/test_gateway_transport.py -v
./scripts/check-bifrost.sh python
```

[LiteLLM CLI tests](test_gateway.py) and [native protocol routes](test_gateway_litellm_protocols.py) check JSON, SSE, zero upstream entries on denial and a second check after a rewrite. [Bifrost test](optional/bifrost_runtime.py) uses a temporary model-scoped virtual key and counts mock connections and bytes for late matches and escaped tool arguments. [Transport tests](test_gateway_transport.py) exercise timeout recovery, disconnects, redirects and header isolation. See the [benchmark scorecard](../benchmarks/SCORECARD.md) for the additional HTTP cost.

## Live policy updates and metrics

Use a dedicated gateway environment. The LiteLLM proxy dependency tree can include
`xds-protos` (observed with 1.86.1), which installs a conflicting copy of
`opentelemetry/proto/common/v1/common_pb2.py`. This can prevent OTLP startup.
Keep the proxy and standalone exporter in separate environments.
Install the checkout with `uv pip install 'bindings/python[gateway,telemetry]'`.
Set the two gateway tokens as above and run the standalone process with a trusted local file.

```sh
streamredact-gateway --gateway litellm --base-url http://127.0.0.1:4000 \
  --model demo --policy ./policy.json --reload-seconds 2 \
  --otlp-metrics-endpoint http://127.0.0.1:4318/v1/metrics
```

Both flags are optional. Replace the entire JSON file by atomic rename. An invalid initial file stops startup.
A missing or invalid replacement leaves the previous guard active, even during extended failures.
Unchanged invalid files are retried at most once every 30 seconds. A new file version is checked on the next poll.
Watch the reload counter and alert on repeated rejections. Each worker polls independently.
A request takes its snapshot after upload and uses it through response inspection.
Use a restart for approval bundles, token changes or changes confined to referenced files.
Hot reload requires a trusted writer and cannot be combined with `--approval`.

The CLI exports OTLP/HTTP metrics every ten seconds to loopback HTTP or HTTPS.
Embedded ASGI callers can supply `meter=` and a file path with `reload_seconds=` to
`create_gateway` and must run ASGI lifespan. The caller owns that meter.
The only instrument attributes are protocol and outcome.

| Instrument | Meaning |
| --- | --- |
| streamredact.gateway.decisions | Request inspection outcomes (allow, deny, error). An allow does not imply successful delivery. |
| streamredact.gateway.inspection.duration | Request inspection seconds excluding upload, authentication, upstream and response processing. |
| streamredact.gateway.policy.reloads | Applied updates, rejected polls or restoration of the original file after an error. |

Run `python -I integration/optional/test_operations.py -v` with the extras installed.
