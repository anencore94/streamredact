# StreamRedact

**Redact sensitive bytes before they leave your stream.**

Inspect the last trusted version of a message in an agent, gateway or log exporter. If you have a decoded field, filter it before encoding. If you have a JSON body, mask selected strings before compression and transport without rebuilding the document.

In a [Rust benchmark](https://github.com/anencore94/streamredact/blob/main/benchmarks/json-stream/README.md) on Apple M2, masking one late match in a 1 MiB decoded field took 0.295 ms versus 0.638 ms for a serde_json round trip with 8 KiB stream reads. With one match every 16 bytes the advantage narrowed to 1.04×. These are synthetic in-memory measurements. [Choose an integration point and test the receiver](https://github.com/anencore94/streamredact/blob/main/docs/egress.md).

A log reader gets `ticket DEMO-12` and then `3456 closed`. Neither chunk contains the full ID. StreamRedact remembers enough of the first read to produce `ticket [ID] closed`.

- **Filter a stream** to delete matches or replace them with a marker. Earlier bytes can leave immediately and cannot be recalled.
- **Block a request** when denial must mean zero provider bytes. Hold the entire request, scan it and only connect or send after an allow decision.

```sh
python -m pip install 'streamredact==0.4.0'
```

```python
from streamredact import Redactor

r = Redactor(patterns=[r"DEMO-[0-9]{6}\b"], replacement=b"[ID]")
out = r.push(b"ticket DEMO-12") + r.push(b"3456 closed") + r.finish()
assert out == b"ticket [ID] closed"
print(out.decode())
```

Omit `replacement` to delete the ID. Keep every return value in order and call `finish()` once per field. The trailing `\b` prevents a partial match on `DEMO-1234567`.

```sh
printf 'ticket DEMO-123456 closed' | streamredact redact --pattern 'DEMO-[0-9]{6}\b' --replacement '[ID]' --count
```

Expect `ticket [ID] closed` on stdout and a group count of 1 on stderr. Change the ID to `DEMO-1234567` and the CLI preserves it with a count of 0. A streaming filter can emit early. For zero provider bytes on denial, hold the request until inspection finishes.

StreamRedact checks AI agent tool arguments and results locally before they leave your runtime. It scans bytes for bounded regular expressions, nearby keywords and excerpts of protected source code. The optional LiteLLM adapters cover strict Chat transcripts and unified Chat, Messages and Responses checks. It requires CPython 3.10 or later. The build workflow targets macOS arm64 and Linux x86_64 and aarch64 with glibc. Building from source requires a compatible Rust toolchain. The macOS wheel targets Apple Silicon on macOS 11 or later. Linux wheels target x86_64 and aarch64 with glibc 2.17 or later.

## Quickstart

For a local wheel, add `--no-index --find-links ./wheels` to the install command. From a source checkout, use `python -m pip install ./bindings/python` instead.

```sh
python -m pip install 'streamredact==0.4.0'
streamredact evaluate --demo
streamredact scan --preset secrets --preset pii-kr .   # rule, line, column; never the value
streamredact presets --patterns                         # list the built-in rules
```

The demo runs eight synthetic agent cases on your machine, including a renamed pricing function and a payment-card near miss. To evaluate your own cases, save a policy and labeled JSON lines, then run the following commands in an empty working directory.

```sh
printf '%s\n' '{"dlp_patterns":["PROJECT-ORION"]}' > policy.json
printf '%s\n' '{"expect":"block","result":"PROJECT-ORION"}' '{"expect":"allow","result":"public notes"}' > cases.jsonl
streamredact evaluate --policy policy.json cases.jsonl --json
```

Each line has an `expect` value of `allow` or `block` and one of `result` (text), `tool` plus `arguments` (name and JSON string), or `chat` (Chat Completions object). The report shows counts, recall, false-positive rate and up to 20 mismatch line numbers. Exit codes are 0 for agreement, 1 for mismatches and 2 for input errors. The base install runs the evaluator offline. Install the `litellm` extra to run the proxy adapter.

**LiteLLM request masking** in 0.3.0 covers matches beyond the first 1,000. On 0.2.1, keep LiteLLM in `block` mode if a field could contain more than 1,000 matches. In that version `NamedRules.mask` can leave later matches unchanged. This limit does not apply to the streaming redactor above. See the [installed masker check](https://github.com/anencore94/streamredact/blob/main/integration/gateways.md#check-the-installed-request-masker).

Use the same presets in code:

```python
from streamredact_adapter.findings import NamedRules

rules = NamedRules({"dlp_presets": ["secrets", "pii-kr"], "dlp_patterns": [r"\bPROJECT-ORION\b"]})
print(rules.first(b"deploy with AKIA" + b"Q7ZK3M2PLX4WN8RT"))   # ('secrets/aws-access-key-id', 12, 32)
print(rules.mask("card 4111 1111 1111 1111"))                  # ('card [REDACTED:pii-kr/payment-card]', [...])
```

For LiteLLM, set `guardrail: streamredact_adapter.litellm.StreamRedactGuardrail` with `mode: [pre_call, post_call]` and `dlp_presets` to check Chat Completions, Anthropic Messages and Responses requests and replies, including streams.

## Optional precision controls

A log can contain both an order ID and a checksum-valid test card. Select only the card regex for validation. To inspect consistently renamed source, pair the byte index with a token index.

~~~python
from streamredact_native import CodeIndex, RenameIndex, Scanner
from streamredact_adapter.agent import AgentPolicy

reference = [b"def estimate_quota(units): return units * 137 + 1234567"]
policy = AgentPolicy(Scanner([r"\b4[0-9]{15}\b"], [], luhn=[0]),
                     code_index=CodeIndex(reference, width=48),
                     rename_index=RenameIndex(reference, tokens=12))
assert not policy.inspect_tool_result("4111111111111119")
assert policy.inspect_tool_result("4111111111111111")
assert policy.inspect_tool_result("def cost(n): return n*137+1234567")
~~~

Use complete number patterns with 13–19 digits. A rename window requires a repeated identifier. Evaluate similar public code for false alarms.

## Local agents and cross-turn inputs

Run `streamredact-tool-hook --print-config /absolute/path/to/policy.json` in a dedicated virtual environment. Review and merge the POSIX PreToolUse hook into Claude Code settings or Codex hooks.json. Trust it in Codex before relying on it. Generic denials block matched arguments. An empty JSON object preserves existing permissions. Host-level launch failures can still bypass hooks.

```python
from streamredact_native import Scanner
from streamredact_adapter.sessions import SessionGuard

sessions = SessionGuard(Scanner([r"DEMO-[0-9]{6}"], []), ttl=300, capacity=128)
assert not sessions.inspect("tenant", "chat", 0, b"DEMO-12")
assert sessions.inspect("tenant", "chat", 1, b"3456")
sessions.close("tenant", "chat")
```

Use authenticated host IDs and ordered turns from zero. Refuse dispatch on exceptions. The map keeps a sensitive raw suffix of up to 1,025 bytes, a digest, identifiers and metadata per session. Expiry is checked on access. An identical latest retry reuses the verdict. An approved field commits immediately. For a single session use `scanner.turn_scan().inspect(field_bytes)` on a retained scan object. For complete Chat transcripts, `dlp_cross_turn: true` in an agent policy combines user and tool text within one request. It is off by default.

## Use a LiteLLM or Bifrost gateway

Install the development wheel with the `gateway` extra. In an activated environment with the wheel in `./wheels`, run the following commands after setting `STREAMREDACT_CLIENT_TOKEN` and `STREAMREDACT_UPSTREAM_TOKEN` to different secrets. The latter is your Bifrost virtual key or LiteLLM proxy key.

```sh
python -m pip install 'streamredact[gateway]==0.4.0'
printf '%s\n' '{"dlp_patterns":["DEMO-[0-9]{6}"]}' > policy.json
streamredact-gateway --gateway bifrost --base-url http://127.0.0.1:8080 --model openai/gpt-4o-mini --policy policy.json
```

For LiteLLM, replace the last command with `streamredact-gateway --gateway litellm --base-url http://127.0.0.1:4000 --model demo --policy policy.json`. Point the client to `http://127.0.0.1:8787/v1` with the client bearer token and the same model. The default route serves Chat Completions. Select `--protocol responses` for POST `/v1/responses` or `--protocol anthropic` for POST `/v1/messages` with `x-api-key` and `anthropic-version: 2023-06-01`. Use self-contained text and client function history. For private Python logic, `streamredact_adapter.gateway.create_gateway` accepts `rewrite(dict) -> dict` before final validation and `allow_if(dict) -> bool` after DLP. Both may be async. Blocking Python runs on the event loop. The CLI never loads custom code.

A local Pi agent can use the Chat endpoint with its `openai-completions` provider and the proxy client credential. Agent mode checks plain user text blocks separately and together. Set `"dlp_normalize": true` in the JSON policy to also compare a Rust NFKC view without invisible separators, whitespace and ASCII hyphens. Keep rules for the original and compact spellings. Comparison never edits the forwarded text.

For text-only Chat sessions, `--inspect-output` inspects one JSON or SSE completion before releasing any text. A rejected last delta withholds the entire answer. This delays the first token and rejects tool-call responses. The defaults allow 4 MiB and 120 seconds per attempt. A repeatable `--quality-pattern` rejects privacy-safe text matching a quality rule. Only set `--fallback-base-url` and a separate `STREAMREDACT_FALLBACK_TOKEN` if both destinations may receive the same request. One extra attempt can incur a second charge. Quality misses cool the affected origin for 30 seconds when fallback is enabled. Privacy denials never retry.

For a separately installed PyO3 extension, pass `native_hook=your_module.create_hook()` to `create_gateway`. Its `rewrite(protocol, body)` receives immutable JSON bytes after any Python rewrite and returns bytes or `None` for no change. The gateway checks the final size, JSON, model, schema and DLP rules. Then `allow(protocol, body)` must return a boolean before the Python veto and forwarding. Protocol names are `chat`, `responses` and `anthropic`. Synchronous hooks occupy the event loop even when Rust releases the GIL. The development SDK and sample private extension are separate build inputs and are not installed with this wheel. Restrict direct access to the backend. To run the same policy inside LiteLLM, set `dlp_policy_file` to the absolute JSON path on a default-on `StreamRedact` pre-call guardrail and remove inline DLP options.

## Integrate with agent platforms

The development wheel includes `streamredact_adapter.kagent.KagentChatGuard` for a single Chat Completions model and `streamredact_adapter.mcp.McpGuard` for a trusted stateless MCP JSON service. Both take an ASGI app and an `AgentPolicy`. Use a dedicated origin for each service. A denied tool argument prevents dispatch. A denied tool result returns a fixed MCP error after execution.

The optional `[substrate]` extra installs the gRPC and Envoy protobuf dependencies for `streamredact_adapter.substrate.SubstrateEgressProcessor`. The experimental Agent Substrate egress callback receives HTTP headers and Actor identity only. Model and tool bodies require the corresponding application guards.

## Run the CLI with a specific Python interpreter

Use `python -m streamredact` when the console script is missing from your PATH or multiple virtual environments are installed. The [module tests](https://github.com/anencore94/streamredact/blob/main/integration/optional/test_cli_entrypoints.py) compare both entry points with binary input. On the published 0.2.1 wheel use `python -m streamredact_adapter.cli` instead.

```sh
python -m streamredact --version
python -m streamredact redact --help
python -m streamredact evaluate --demo
```

## Scan bytes in Python

Install the published package in a Python virtual environment. It includes the agent and code APIs.

```sh
python -m pip install 'streamredact==0.4.0'
```

```python
from streamredact_native import Scanner

scanner = Scanner(
    [r"\bDEMO-[0-9]{6}\b"],
    [("account", "transfer", 12)],
)

assert scanner.scan_chunks([b"demo-", b"123456!"]) == (0, 0, 11)
assert scanner.scan_chunks([b"ordinary text"]) is None
```

Compile the policy once and reuse it. Each `scan_chunks` call scans one logical field from its complete sequence of chunks. The scanner returns the first hit as `(rule_index, start_byte, end_byte)`, with a zero-based rule index and an exclusive end. If multiple rules match at the same start byte, declaration order breaks the tie. The checkout keeps the GIL for a single chunk of at most 256 bytes to avoid thread handoff overhead. Larger or multi-chunk scans release the GIL.

### Scan a field as chunks arrive

Starting with 0.1.3, call `Scanner.scan()` once per incoming field. Pass each chunk to `push()` and call `finish()` when the field ends.

```python
def inspect_field(scanner, incoming_chunks):
    field = scanner.scan()
    for chunk in incoming_chunks:  # immutable bytes from this field, in order
        hit = field.push(chunk)
        if hit is not None:
            return hit
    return field.finish()

assert inspect_field(scanner, [b"demo-", b"123456!"]) == (0, 0, 11)
```

Each field owns its scan state and keeps the compiled policy alive. A hit from `push()` is final. A `None` from `push()` is provisional. A small field can yield its first hit at `finish()`. Wait for that final check before allowing the field. Calling `finish()` closes the session, and later calls on it raise `RuntimeError`. Use a separate session for each independent field. Byte offsets start at zero for each.

## Guard a tool call and its result

A coding agent can check a proposed tool call before dispatch and check the output before inserting it into a prompt. This example runs locally with the base wheel.

```python
from streamredact_adapter.agent import AgentPolicy
from streamredact_native import CodeIndex, Scanner

source = b"def estimate_quota(units):\n    return units * 137 + 1234567"
index = CodeIndex([source], width=48)
policy = AgentPolicy(Scanner([r"\bDEMO-[0-9]{6}\b"], []), code_index=index)

def checked_call(dispatch, name, arguments):
    if policy.inspect_tool_call(name, arguments):
        raise PermissionError("blocked tool arguments")
    result = dispatch(name, arguments)
    if policy.inspect_tool_result(result):
        raise PermissionError("blocked tool output")
    return result

def read_example(name, arguments):
    return "Build completed successfully."

assert checked_call(read_example, "read_file", '{"path":"build.log"}') == "Build completed successfully."
assert policy.inspect_tool_call("upload", r'{"key":"DEMO-\u003123456"}')
assert policy.inspect_tool_result("def estimate_quota(units): return units*137+1234567")
```

Only release the returned value after both checks succeed. Each method returns `True` on a match. Unsupported inputs raise `ValueError` and must stop dispatch or forwarding. Pass a JSON object string as arguments and a string as the result. The inspector checks raw text and the decoded strings and keys of JSON containers. A text result can be source code, compiler output or a JSON document. For a full Chat Completions dictionary, call `policy.inspect(request)` before sending.

For a file arriving in chunks, check the contents locally with one fresh session per file.

```python
scan = index.scan()
scan.push(b"def estimate_quota(units):\n")
scan.push(b"\treturn units*137+1234567")
source_id, start, end = scan.finish()
assert source_id == 0 and start == 0
```

The code index keeps normalized references in local memory and checks candidates against the original normalized bytes. It counts contiguous, case-sensitive bytes after removing ASCII whitespace everywhere, including inside literals. `width` defaults to 64 and accepts 32 to 1,024. The input references together can occupy 1 MiB and each must contain at least one normalized window. `index.index_bytes` reports heap bytes for the table, normalized sources and their descriptors. A match returns the source's position in the input list and the byte range in the original result. A copied common header can trigger a match. Renaming identifiers or changing punctuation may remove every matching window.

## Inspect an incoming Chat Completions request

The plain-text gateway uses `streamredact_adapter.ingress.ChatDlpIngress(app, scanner)`. It scans UTF-8 message text as the JSON arrives, then replays an allowed request after the final decision. When the incremental decoder encounters duplicate keys or additional fields, the middleware applies the parsed policy to the held body. A disconnected upload is discarded.

A caller building its own gateway can open a `scanner.chat_stream()` session and `push(bytes)` for each incoming chunk. At end of body, `finish()` returns `"allow"`, `"match"` or `"defer"`. Hold all outbound body bytes until the final decision. A `"defer"` result requires decoding the whole request and applying the parsed policy before forwarding. Use a fresh session per request.

## Block matching prompts before a LiteLLM provider call

Install the adapter extra in the proxy's Python environment. The development scenario suite uses LiteLLM 1.113.0.

```sh
python -m pip install 'streamredact[litellm]==0.4.0'
```

Save this as `litellm.yaml`.

```yaml
model_list:
  - model_name: demo
    litellm_params:
      model: openai/gpt-4o-mini
      api_key: os.environ/OPENAI_API_KEY

guardrails:
  - guardrail_name: streamredact
    litellm_params:
      guardrail: streamredact_adapter.litellm.StreamRedact
      mode: pre_call
      default_on: true
      dlp_patterns:
        - '\bDEMO-[0-9]{6}\b'
      dlp_proximity:
        - [account, transfer, 12]

litellm_settings:
  telemetry: false

general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
```

For a coding agent, add `dlp_agent_mode: true` under the guardrail's `litellm_params`. To detect protected code, add `dlp_code_files` as a list of absolute local paths and optionally set `dlp_code_width`. Select the same reference files on every worker. The agent policy inspects the held JSON after upload, including function definitions, function call arguments and text tool results. The resulting policy can be passed directly to `ChatDlpIngress`.

Save this as `gateway.py`. Both layers compile the named policy from the same config file. Replace the synthetic rules in that file with your own. Restart both layers after changing the policy.

```python
import os
from litellm.proxy.proxy_server import app as proxy
from streamredact_adapter.ingress import ChatDlpIngress
from streamredact_adapter.litellm import load_litellm_scanner

scanner = load_litellm_scanner(os.environ["CONFIG_FILE_PATH"], guardrail_name="streamredact")
app = ChatDlpIngress(proxy, scanner, max_body_bytes=4 * 1024 * 1024, max_in_flight=8)
```

The example admits up to eight uploads per middleware instance and accepts up to 4 MiB of wire JSON per request. A full instance returns HTTP 429 immediately. An oversized request or serialized rewrite returns HTTP 413. The middleware counts bytes on chunked uploads and discards rejected requests before handoff. A slot becomes available when the application consumes the final replay event or the request exits. Both limits default to unlimited. Each upload can hold up to 1 MiB of request data in memory before spilling to a temporary file. Plan for additional memory for incoming chunks, fallback parsing, rewrites and LiteLLM's final parse.

The loader expects one explicitly named, default-on pre-call `StreamRedact` policy with literal rules in a single resolved YAML file. For dynamically managed policies, supply your own compiled `Scanner` to the middleware. Keep the final pre-call guard after callbacks that change message text.

With the example provider's `OPENAI_API_KEY` set in the proxy environment, start the server. Keep the generated master key available to the client.

```sh
export CONFIG_FILE_PATH="$PWD/litellm.yaml"
export LITELLM_MASTER_KEY="sk-$(python -c 'import secrets; print(secrets.token_hex(32))')"
python -m uvicorn gateway:app --host 127.0.0.1 --port 4000
```

From a client shell with the same `LITELLM_MASTER_KEY`, send the following synthetic deny case. Expect HTTP 400 with `Request matched DLP policy`.

```sh
curl -sS -i http://127.0.0.1:4000/v1/chat/completions \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"demo","messages":[{"role":"user","content":"demo-123456"}]}'
```

Each `dlp_proximity` row is `[first keyword, second keyword, maximum gap in bytes]`. With the example policy, `account to transfer` also triggers a block.

## Inspection scope

By default the LiteLLM adapter checks UTF-8 message content and rejects tool payloads. Agent mode accepts Chat Completions function tools, including their schemas, calls and string results. Both modes reject unsupported message shapes such as image parts, structured response schemas and prediction data. Routing metadata, other API routes and response streams fall outside the pre-call adapter. Cross-message scanning requires the explicit Chat option above. Policies should run after callbacks that rewrite provider-bound message text.

Verify a deny case when deploying. LiteLLM can continue starting when custom guardrail initialization fails, so check both that the proxy loaded the guardrail and that denied requests stay out of the provider. The example rules use synthetic values.

The Rust regex engine defaults to ASCII case-insensitive matching. A pattern must consume between 1 and 1,024 bytes, and assertions are limited to ASCII word boundaries and their negation. A proximity rule matches two whole ASCII words in either order. The gap counts bytes, including punctuation and newlines. The policy supports up to 128 rules. Each regex pattern source is limited to 4,096 bytes.

## Filter an iterable

Create one iterator per decoded field. Each one emits nonempty byte chunks as they become available and flushes the final bytes on normal exhaustion.

```python
from streamredact import Scanner, redact_chunks, redact_chunks_async

policy = Scanner([r"DEMO-[0-9]{6}\b"])
parts = [b"ticket DEMO-12", b"3456 closed"]
assert b"".join(redact_chunks(parts, policy=policy, replacement=b"[ID]")) == b"ticket [ID] closed"

async def forward(source, send):
    async for data in redact_chunks_async(source, policy=policy, replacement=b"[ID]"):
        await send(data)
```

To try the async version, append this to the same file and run it as a Python script.
The recording sink collects the filtered bytes in memory.

```python
import asyncio

async def incoming():
    for part in parts:
        yield part

sent = bytearray()

async def record(data):
    sent.extend(data)

asyncio.run(forward(incoming(), record))
assert sent == b"ticket [ID] closed"
```

Joining is convenient for small fixtures. For a live stream, write each result as it arrives. The iterator reads only as needed to produce output. The caller manages the source lifetime. If reading fails or the task is cancelled, pending bytes are discarded and the error propagates. Earlier writes cannot be recalled. For zero-byte denial, hold the complete request and inspect it before dispatch. See the [iterator scenarios](https://github.com/anencore94/streamredact/blob/main/integration/optional/test_chunk_iterators.py).

## Share one JSON policy between the CLI and Python

Save the following as `rules.json`. The JSON string needs two backslashes for the regex word boundary.

```json
{"dlp_patterns":["DEMO-[0-9]{6}\\b"]}
```

Run `python -m streamredact redact --check --policy rules.json` from the same directory.
Then reuse the file in the application without copying the regex into Python.

```python
from streamredact import load_redaction_policy, redact_chunks

policy = load_redaction_policy("rules.json")
parts = [b"ticket DEMO-12", b"3456 closed"]
assert b"".join(redact_chunks(parts, policy=policy, replacement=b"[ID]")) == b"ticket [ID] closed"
```

The loader returns a reusable `Scanner`. Reload explicitly after changing the file.
The accepted keys are `dlp_patterns`, `dlp_presets`, `dlp_proximity` and `dlp_luhn`.
Missing files, invalid rules and unsupported keys raise `ValueError` before filtering.
Stop forwarding if configuration fails.

## Editor support

The wheel ships type information for `streamredact` and `streamredact_native`. Select the environment where you installed it in your editor. With a type checker enabled, passing `"[ID]"` as a replacement is flagged before execution. Use `b"[ID]"` instead. A scan returns either `None` or a tuple of rule index, start byte and exclusive end byte. The [consumer test](https://github.com/anencore94/streamredact/blob/main/integration/optional/test_python_types.py) checks the declared types and exercises a split ID.

## Filter a byte stream

Run `streamredact redact --check --pattern 'DEMO-[0-9]{6}' --replacement '[ID]'` before attaching a pipe. This checks the policy and marker without reading stdin or writing stdout. A diagnostic goes to stderr. Exit 0 means the configuration compiled, and 2 means invalid settings. For `--policy FILE`, use a UTF-8 JSON object up to 1 MiB with unique keys. File diagnostics distinguish unreadable paths, oversized files, encoding errors, invalid JSON and a wrong top-level type without echoing the path or its contents. Remove `--check` to process data. Use `evaluate` on labeled cases to test whether the policy makes the intended decisions. The [preflight tests](https://github.com/anencore94/streamredact/blob/main/integration/optional/test_redact_check.py) exercise valid and invalid policies.

Run `printf 'a DEMO-123456!' | streamredact redact --pattern 'DEMO-[0-9]{6}'` to get `a !`. Repeat `--pattern`, add `--preset`, or use a JSON `--policy FILE` containing patterns, presets, proximity and Luhn settings. The CLI compiles before reading stdin and returns 2 for invalid policies. It treats the entire pipe as one binary field.

For many fields, create a `Scanner(patterns, [])` once and call its `redactor()` for each field. Pass bytes, keep all returned bytes in order and finish exactly once. Deletion may join unrelated fragments and release earlier output. Parse structured data first. Use whole-request blocking when the provider must receive zero bytes on denial.

## Migrating from stream-dlp 0.2.0

Install `streamredact==0.4.0` in a fresh environment. Switch Python imports from `stream_dlp` to `streamredact` and from `stream_dlp_adapter` to `streamredact_adapter`. Use the `streamredact`, `streamredact-gateway` and `streamredact-tool-hook` commands. Update LiteLLM class names from `StreamDlp` and `StreamDlpGuardrail` to `StreamRedact` and `StreamRedactGuardrail`. Change the default guardrail name to `streamredact` and the environment variable prefix to `STREAMREDACT_`. Keep existing `dlp_` policy keys. Recheck a permitted and a denied request before switching traffic.

## JSON stream filtering in 0.3.0

Select multiple JSON string paths and optionally match a sibling field. The filter decodes escapes on selected strings and preserves untouched bytes. Discard partial output on failure. For zero upstream bytes on denial, inspect the full request before dispatch. See the [JSON guide](https://github.com/anencore94/streamredact/blob/v0.4.0/docs/json-stream.md).

Install `streamredact[contextforge]==0.4.0` for the optional CPEX tool hooks. Follow the [MCP gateway guide](https://github.com/anencore94/streamredact/blob/v0.4.0/docs/mcp-gateway.md) for setup and limitations.

## New in 0.4.0

For a standalone gateway, use a separate virtual environment and install
`python -m pip install 'streamredact[gateway,telemetry]==0.4.0'`. The optional
`--reload-seconds 2` polls an unsigned policy file and keeps the last valid
policy on error. The optional `--otlp-metrics-endpoint` takes a full OTLP/HTTP
metrics URL. Avoid installing `xds-protos` in this environment because it can
overwrite OTLP modules. See the [operations guide](https://github.com/anencore94/streamredact/blob/v0.4.0/integration/gateways.md#live-policy-updates-and-metrics).

Try `streamredact scan --preset pii-global --preset finance ./fixtures`
with synthetic inputs first. These opt-in rules detect common shapes. Check
the [rule boundaries](https://github.com/anencore94/streamredact/blob/v0.4.0/docs/presets.md)
before applying them to people’s data.

If upgrading LiteLLM guardrails, replay tool histories before rollout.
Escaped JSON arguments and encoded tool results can now block requests that
previously passed. For MCP clients see the [integration examples](https://github.com/anencore94/streamredact/blob/v0.4.0/docs/interceptors.md).
