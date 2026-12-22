# Intercept decoded MCP tool calls

Development checkout. This in-process adapter implements a narrow subset of
the [experimental SEP-2624 proposal](https://github.com/modelcontextprotocol/experimental-ext-interceptors/blob/main/docs/sep.md).
The core handlers have no dependency on CPEX, LiteLLM or an MCP SDK. For SDK discovery over HTTP, see the [optional extension](#python-sdk-extension).

Install the checkout with `python -m pip install ./bindings/python`. Register
the two methods with a trusted local host and pass their decoded params to
`handle`. The host owns JSON-RPC IDs, authentication and limits.

```python
from streamredact_adapter.interceptors import Interceptors

service = Interceptors([r"DEMO-[0-9]{6}"])
hooks = service.handle("interceptors/list", {"event": "tools/call"})

def dispatch(call, send):
    check = service.handle("interceptor/invoke", {
        "name": "streamredact-check", "phase": "request",
        "event": "tools/call", "payload": call,
    })
    if check["valid"] is not True:
        raise PermissionError("Tool policy denied")
    result = send(call)
    return service.handle("interceptor/invoke", {
        "name": "streamredact-mask", "phase": "response",
        "event": "tools/call", "payload": result,
    })["payload"]
```

Use the method and params object as the request payload. Pass an unwrapped
CallToolResult with text content blocks as the response payload. The handler
masks strings in structured content and metadata too. A remaining match in
a key, embedded JSON or number denies the result. Never return the original
after an error. Revalidate the transformed result against the tool schema.

Reject duplicate keys and oversized input before decoding. Perform validation
after request transformations. Keep the inspected input immutable until sent.
Run in active mode, fail closed on timeout and keep raw values out of logs.
Only the host can guarantee zero bytes to the tool on request denial.
By the response phase the tool may have executed. These synchronous methods
scan independent fields by default. See [joined text blocks](#joined-text-blocks)
for hosts that assemble text from several blocks.

Keep LiteLLM 1.113.0 and CPEX 0.1.4 in separate environments because they
require incompatible versions of rich. Use the [ContextForge plugin](mcp-gateway.md)
inside a compatible gateway. For raw JSON and SSE use the native Go relay.

Run `python -I integration/optional/test_interceptors.py` against the installed
wheel. Ten handler tests, six Python SDK tests and seven CPEX tests passed on Python 3.12. The [Go SDK probe](#go-interceptor-client) runs separately. See the [hook measurements](../benchmarks/mcp/README.md#decoded-hook-comparison).

See the [finance control matrix](finance.md) for a payment host that validates
approved terms, checks a trusted screening decision and verifies the masked receipt.

## Python SDK client

Install the development checkout and the tested SDK with
`python -m pip install ./bindings/python 'mcp==2.4.0'`.
The SDK can enforce the policy inside the process that calls tools.
This uses its client middleware API and requires no server extension.

```python
from mcp import Client
from streamredact_adapter.interceptors import Interceptors

hooks = Interceptors([r"DEMO-[0-9]{6}"])

async def read(url, path):
    async with Client(url, middleware=[hooks.middleware]) as client:
        return await client.call_tool("read", {"path": path})
```

Keep the guard last so it sees the final outgoing arguments and the first
incoming result. Leave caching off and avoid extensions or other layers
that change messages after inspection. Use trusted tools and transports.
Do not retry a denied call through an unguarded client. Non-tool messages
including initialization, discovery and notifications pass through unchanged.

For `tools/call`, a request denial raises `PermissionError` before dispatch.
A dispatch exception becomes a generic error since its details may contain
sensitive bytes. A result denial also raises `PermissionError`. Either can
occur after a tool executes. Only text blocks with optional structured
content are supported. The middleware does not cover progress events,
input-required exchanges, SDK traces or server logs. Use this only with
tools whose output schemas permit the replacement text.

The [loopback test](../integration/optional/test_mcp_client.py) counts POSTs
and body bytes after discovery, then mixes allowed, denied and masked calls
on one client. It exercises the Python SDK over Streamable HTTP. The middleware works independently of the draft extension.

## Python SDK server

Use the server hook when you operate the tool service and callers cannot
install a plugin. Install the development checkout with
`python -m pip install ./bindings/python 'mcp==2.4.0'`. Save this example
as `demo_server.py` and run `python demo_server.py`. It uses an in-process
SDK connection with an ordinary client and synthetic data.

```python
import asyncio

from mcp import Client, MCPError
from mcp.server.mcpserver import MCPServer
from streamredact_adapter.interceptors import Interceptors

hooks = Interceptors([r"DEMO-[0-9]{6}"])
server = MCPServer("reports", middleware=[hooks.server_middleware])
calls = []

@server.tool()
def report(query: str) -> str:
    """Return a synthetic report."""
    calls.append(query)
    return "record DEMO-123456"

async def main():
    async with Client(server) as client:
        try:
            await client.call_tool("report", {"query": "DEMO-123456"})
        except MCPError as exc:
            assert exc.code == -32000
        else:
            raise AssertionError("expected denial")
        assert calls == []
        result = await client.call_tool("report", {"query": "public"})
        assert calls == ["public"]
        assert result.content[0].text == "record [REDACTED]"
        print(result.content[0].text)

asyncio.run(main())
```

| Where the check runs | What happens to a denied request |
| --- | --- |
| Client middleware | The tool server receives zero additional HTTP requests or body bytes. |
| Server middleware | The server receives the request. The tool handler does not run. |
| Both | The client can stop transmission. The server checks calls from other clients too. |

Register the server guard last, inside trusted request transformations.
It checks the decoded request before SDK parameter validation. The handler
owns validation of defaults, derived values, authorization and side effects.
The hook masks text blocks, structured data and metadata on complete successful
tool results. Only use schemas that allow the replacement string. A handler
failure, unsupported result or denied call produces the same generic MCP
error. Treat that error as terminal because the tool may already have run.

The SDK may log errors or emit progress before the hook receives the final
result. Apply separate logging and notification controls. Keep transport
size limits and authentication in place. This example targets the provisional
SDK 2.4.0 middleware interface. The [HTTP and in-process tests](../integration/optional/test_mcp_client.py)
exercise both placements.

## Python SDK extension

When a host already routes interceptor events, register the two draft
methods on a **trusted policy service** using the checkout and `mcp==2.4.0`.

```python
from mcp.server.mcpserver import MCPServer
from streamredact_adapter.mcp_extension import InterceptorExtension

policy = MCPServer("policy", extensions=[InterceptorExtension([r"DEMO-[0-9]{6}"])])
app = policy.streamable_http_app(stateless_http=True, json_response=True)
```

The service advertises `io.modelcontextprotocol/interceptors` with
`supportedEvents: ["tools/call"]`. Registration alone does **not** intercept
any tool. A trusted host must discover both hooks via `interceptors/list`,
invoke validation via `interceptor/invoke`, dispatch only on explicit
`valid: true`, then invoke mutation and return only its resulting payload.
Stop on missing capabilities, missing hooks, timeout, error or malformed
decisions. Keep the policy service local or separately authenticate and
protect its transport. It receives the original arguments and results.
The zero-byte guarantee concerns denied requests to the target tool.

The [two-service test](../integration/optional/test_mcp_client.py) uses
the Python SDK over loopback HTTP for discovery, denial, masking and an
unsupported result. It uses the same method declarations on both sides.
For the working group’s Go wire format use the separate extension below.

## LiteLLM MCP client

Use this checkout adapter when your Python app owns the loop between a
model and an MCP server. The [local demo](../examples/mcp/litellm_tools.py)
discovers one tool, blocks an escaped ID before execution and prints
`found [REDACTED]` on the allowed call. It needs no model or provider key.
Use a fresh Python 3.12 environment and run from the repository root.

```sh
python -m pip install ./bindings/python 'litellm[proxy]==1.113.0' 'mcp==2.4.0'
python -I examples/mcp/litellm_tools.py
```

The adapter calls LiteLLM's `load_mcp_tools` and `call_openai_tool`.
Pass an already opened MCP client. Reuse the compiled policy across calls.

```python
from streamredact_adapter.litellm_mcp import LiteLLMTools

guard = LiteLLMTools([r"DEMO-[0-9]{6}"])

async def guarded_turn(session, model_turn):
    catalog = await guard.load_mcp_tools(session)
    # The application authorizes the selected tool before returning the call.
    call = await model_turn(tools=catalog)
    result = await guard.call_openai_tool(session, call)
    return " ".join(block.text for block in result.content)
```

- **Discovery** contacts the MCP server. The adapter checks the OpenAI
  function definitions that LiteLLM returns. A restricted field, duplicate
  name or unfinished cursor chain withholds the catalog.
- **Dispatch** accepts a complete Chat function call with JSON string
  arguments. It checks the raw spelling, name, decoded keys, values and
  embedded JSON. Duplicate keys, invalid JSON, non-finite numbers and
  non-object roots fail before `tools/call`. The checked argument object
  goes to LiteLLM without another JSON round trip in the adapter.
  The native decoder handles ASCII JSON objects up to four levels
  deep (including the root), with at most 16 keys per object and 256
  keys across the tree. Each object has its own duplicate-key check.
  Values may be objects, strings (including escaped Unicode), booleans,
  nulls and numbers with up to 18 digits before the decimal point. For decimal
  fractions and exponents up to 32 characters per token, Python converts
  the validated token to a finite float, preserving signed zero. Arrays,
  objects beyond these limits, longer numbers and literal non-ASCII
  input use the strict Python decoder. Both paths preserve key
  order and JSON types. The string `"false"` stays distinct from the
  boolean `false`.
  For large escaped Unicode arguments, the standard policy can check
  decoded keys and string values in Rust before constructing Python strings.
  A bounded sample selects this optimization. A sample miss still checks
  the full object. Python checks the name, numbers and embedded JSON before
  dispatch. Custom transforms and audit mode keep the original check order.
- **Return** masks text blocks, structured content and metadata. It checks
  the space-joined view by default. Match the host's actual separator with
  `text_block_separator`. A tool error, unsupported content or residual match
  withholds the result. The tool may already have executed. Do not retry
  automatically or return the original text.

Use a trusted server and enforce authorization, timeouts, size limits and
output schema validation in the host. Keep the provider guard on the model
route. Installing the package alone leaves direct calls to LiteLLM or the
SDK unchanged.

The [loopback test](../integration/optional/test_litellm_clients.py) used
LiteLLM 1.113.0 and 1.115.0.dev1, MCP 2.4.0 and the OpenAI Python client.
After discovery, rejected calls added zero HTTP POSTs and zero body bytes
at the tool server. The synthetic provider returned a function call, the
tool ran once and the next Chat request carried the masked text. A separate
in-process server exercised pagination, duplicate names and repeated cursors.

## OpenAI Responses and MCP

Use the [same checkout and local demo](#litellm-mcp-client) for a
Responses client. LiteLLM converts the checked catalog into flat function
definitions. The application selects and authorizes one call, including
its arguments, against a trusted session. Pass the approved tool name
from your routing policy and the matching `call_id`. The output item's
`id` identifies a different object.

```python
from streamredact_adapter.litellm_mcp import LiteLLMTools
from streamredact_adapter.responses import completed_response_async

guard = LiteLLMTools([r"DEMO-[0-9]{6}"])

async def run_lookup(session, client, prompt, authorize):
    tools = await guard.load_response_tools(session)
    events = await client.responses.create(
        model="demo", input=prompt, tools=tools, stream=True,
    )
    async with events:
        turn = await completed_response_async(events)
    call_id = authorize(turn, "lookup")  # Raise on missing or disallowed arguments.
    result = await guard.call_response_tool(
        session, turn, call_id=call_id, expected_name="lookup",
    )
    if len(result.content) != 1 or result.content[0].type != "text":
        raise ValueError("Expected a single text block")
    return {"type": "function_call_output", "call_id": call_id,
            "output": result.content[0].text}
```

For a non-streaming call, pass the completed response directly. For a
synchronous stream, use `completed_response(events)` inside its context
manager. The adapter accepts an SDK response or a decoded dictionary.
It checks completion of the turn and the selected function, unique call
IDs, the expected name and the argument policy. A missing completion
status, namespace, program caller or asynchronous function request can
make routing ambiguous. This adapter supports only completed, direct,
unnamespaced function calls without an asynchronous execution flag.

Other output items are never executed. Authorize each additional call
separately and track executed IDs in the host across retries. An error
while checking a result can occur after execution. Withhold it and avoid
replaying the call. Keep the model guard on the next turn, including
any history you resend. The [loopback test](../integration/optional/test_litellm_clients.py)
exercises both response modes through LiteLLM, the OpenAI SDK and an
HTTP MCP server. It checks zero additional tool POSTs or provider
bytes on a rejected dispatch and verifies the masked follow-up request.

## Anthropic Messages and MCP

For a LiteLLM proxy serving Anthropic Messages, use the [checkout
setup](#litellm-mcp-client) with the Anthropic Python SDK. The [local
demo](../examples/mcp/litellm_tools.py) also runs with a synthetic
decoded message. For a streaming client, consume the SDK event iterator
from the beginning and wait for a final tool turn before authorizing
a call.

```python
from streamredact_adapter.litellm_mcp import LiteLLMTools
from streamredact_adapter.messages import completed_tool_message_async

guard = LiteLLMTools([r"DEMO-[0-9]{6}"])

async def run_ticket(session, client, prompt, authorize):
    tools = await guard.load_message_tools(session)
    async with client.messages.stream(
        model="demo", max_tokens=256, tools=tools,
        messages=[{"role": "user", "content": prompt}],
    ) as events:
        message = await completed_tool_message_async(events)
    tool_id = authorize(message, "lookup")  # Reject disallowed names and inputs.
    result = await guard.call_message_tool(
        session, message, tool_use_id=tool_id, expected_name="lookup",
    )
    if len(result.content) != 1 or result.content[0].type != "text":
        raise ValueError("Expected a single text block")
    return {"type": "tool_result", "tool_use_id": tool_id,
            "content": result.content[0].text}
```

Use `completed_tool_message(events)` with a synchronous SDK stream.
These helpers expect an assistant turn ending in `tool_use`. They check
block order and completion, decode input JSON deltas with duplicate-key
rejection, and compare the resulting object with the final SDK block.
A truncated stream, conflicting input, or extra event after
`message_stop` raises `MessageNotCompleted`. SDK and transport errors
propagate. Set timeouts and input limits in the host.

For a non-streaming call pass the final `messages.create` result directly.
**Decoded SDK objects cannot reveal duplicate keys or the original
escape spelling.** Validate the wire JSON upstream if either matters.
The adapter copies the selected input containers before inspection,
preserving decoded types and checking embedded JSON. It rejects cycles,
shared containers, non-finite numbers and non-JSON values. A selected
call must be a direct `tool_use` with a unique ID and the authorized name.
Server tools, toolset routing and delegated calls are unsupported.

Send the returned block in the next user message with the checked
assistant history. Guard that model request separately. Record successful
IDs and avoid retries after an uncertain execution or a denied result.
The [loopback test](../integration/optional/test_litellm_clients.py)
covers both SDK modes through LiteLLM and an HTTP MCP server, including
rejected inputs with zero additional tool POSTs and provider bytes.

## Joined text blocks

If a host appends text blocks with no delimiter, enable
`Interceptors(patterns, join_text_blocks=True)` or
`InterceptorExtension(patterns, join_text_blocks=True)` in a development
checkout. For ContextForge set `dlp_join_text_blocks: true` under plugin
`config`. This setting defaults to false so independent records stay independent.

After normal per-block masking, the policy checks the concatenated text
of one result, including decoded values if it forms JSON. For example,
`DEMO-12` followed by `3456` triggers a denial under `DEMO-[0-9]{6}`.
The host must discard the whole result on denial. This happens after tool
execution and does not undo side effects. Safe results retain their original
block boundaries. The extra check allocates a joined string, so bound result
sizes, block counts and separator length. It does not combine metadata or
separate calls.

### Match the host's separator

LiteLLM's Responses MCP result formatter inserts one space between text
blocks. A policy matching `DEMO [0-9]{6}` would miss `DEMO` and `123456`
if it only inspected the individual blocks or joined them without a space.
Run the response hook before passing the result to the formatter.

```python
from streamredact_adapter.interceptors import Interceptors

hooks = Interceptors(
    [r"DEMO [0-9]{6}"], join_text_blocks=True, text_block_separator=" ",
)
```

Use the same keywords on `InterceptorExtension` and FastMCP's
`StreamRedactMiddleware`. For a host that inserts a newline, set
`text_block_separator="\n"`. ContextForge accepts the corresponding
settings under the plugin's `config` key.

```yaml
dlp_patterns: ['DEMO [0-9]{6}']
dlp_join_text_blocks: true
dlp_text_block_separator: " "
```

The default separator is empty. A nonempty separator requires joined
checks. Each check uses one exact separator, including around empty blocks.
If the host filters, trims or rewrites blocks, inspect its final rendered
text too. This option covers text blocks in one MCP result. The LiteLLM
guardrail's `dlp_join_tool_results` option covers adjacent tool results.

The [SDK test](../integration/optional/test_litellm_clients.py) uses
LiteLLM 1.113.0 and 1.115.0.dev1's formatter on synthetic text blocks and
sends allowed output through the OpenAI client and a local Responses proxy.
The protected pair opens zero provider connections and sends zero bytes.
The near miss reaches the provider once. The test wires the hook explicitly.
It does not exercise automatic MCP server discovery inside LiteLLM.

## Go interceptor client

The [working group's Go SDK](https://github.com/modelcontextprotocol/experimental-ext-interceptors/tree/b488d14e34564dbe4e325632bd73d5f29b25af78/go/sdk)
at `b488d14` uses different request and result envelopes from the draft
examples. On a policy service dedicated to this client, use this registration.

```python
from mcp.server.mcpserver import MCPServer
from streamredact_adapter.mcp_extension import GoInterceptorExtension

policy = MCPServer("policy", extensions=[GoInterceptorExtension([r"DEMO-[0-9]{6}"])])
app = policy.streamable_http_app(stateless_http=True, json_response=True)
```

| Client | Request payload | Approval | Mutation |
| --- | --- | --- | --- |
| Draft example | `{method, params}` | `valid` | `modified`, `payload` |
| Go SDK | `{name, arguments}` | `validation.valid` | `mutation.modified`, sanitized `mutation.payload` and `payload` |

The pinned [Go chain](https://github.com/modelcontextprotocol/experimental-ext-interceptors/blob/b488d14e34564dbe4e325632bd73d5f29b25af78/go/sdk/interceptors/chain/chain.go#L221-L263)
treats requests as receiving and responses as sending. The sample client
pins one request validator and one response mutator. If adding request
mutations on a sending client, validate the final bytes before dispatch.
The [host](../integration/optional/interceptorhost/dispatch.go) also rejects
an error severity on a positive verdict or one of its messages. A warning
on a valid decision passes.

Choose one extension per endpoint. The two advertise the same methods.
The Go client decoded a missing validation record against the draft endpoint.
Require a present, positive validation decision and reject method errors or
missing fields. Enforce the [same host controls](#python-sdk-extension)
and never retry a denied invocation using a different wire format.

The [loopback probe](../integration/optional/interceptorhost/main.go) uses
Go MCP SDK 1.7.0 and the working group's method registration and typed
results against the Python SDK 2.4.0 server. It checks discovery, a clean
call, escaped denial, malformed arguments, clean and masked copies, and
an unsupported response.

The [Go host example](../integration/optional/interceptorhost/dispatch.go)
also runs the working group's `chain.Chain` against two independent
Streamable HTTP servers. It requires a stable policy service with both
active hooks and connects to the target only after an explicit positive
decision. Checking only the chain status could allow a missing validator
record to go unnoticed.

| Scenario | Target | Caller receives |
| --- | --- | --- |
| Protected path, missing validation record or missing hook | Zero POSTs and body bytes | Request withheld |
| Clean path | One execution | Clean text |
| Protected text result | One execution | Masked text |
| Protected embedded JSON, tool error or missing mutation record | One execution | Result withheld |

The [test harness](../integration/optional/test_mcp_go.py) also proves that
the host never retries a denied result. This small example only releases
one text block. It discards structured output and metadata and does not
cover retries, other events, SDK versions or gateway logs. The policy
server sees the original contents, so secure that connection separately.

With the checkout and Python SDK installed, run from the repository root.

```sh
probe=$(mktemp -d)
(cd integration/optional/interceptorhost && go build -mod=readonly -o "$probe/client" .)
python -I integration/optional/test_mcp_go.py "$probe/client"
```

## Go gRPC client interceptors

The separate module in [`integration/grpc`](../integration/grpc) adds
fail-closed client unary and send-stream interceptors on top of the local Go
SDK. Request denial stops before the unary invoker, so it adds zero server
calls. Stream checks are per message: accepted messages were already delivered,
cross-message matches are not detected and server streams are not inspected.
Nil engines, mapping failures and scanner failures return generic statuses
without logging content. Masking is not provided because arbitrary protobuf
rewrites are unsafe. See the [gRPC integration guide](grpc.md) for registration,
explicit message-to-text mapping, protobuf reflection, status codes and bufconn
test commands.

## FastMCP 3 server

Use this checkout integration for a standalone FastMCP server that executes
foreground tools. It runs inside the server. A client can keep its existing
MCP configuration. In a fresh Python 3.12 environment, run these commands from
the repository root.

```sh
python -m pip install './bindings/python[fastmcp]'
python -I examples/mcp/fastmcp_demo.py
python -I integration/optional/test_fastmcp.py
```

The [demo](../examples/mcp/fastmcp_demo.py) needs no network or API key.
It blocks an escaped identifier before execution. A public query runs once
and returns `Found record [REDACTED]`. The extra pins standalone FastMCP 3.4.16
and MCP 1.30.0. Use a separate environment for the MCP 2.4 SDK examples.

```python
from fastmcp import FastMCP
from streamredact_adapter.fastmcp import StreamRedactMiddleware

server = FastMCP("reports")
server.add_middleware(StreamRedactMiddleware(
    [r"DEMO-[0-9]{6}"], join_text_blocks=True,
))
```

Install the middleware once. Keep the checked arguments unchanged until
execution and return the checked result unchanged. If other middleware
rewrites values, repeat the check at the final boundary. Make sure your
output schema accepts the replacement marker.

- The server receives the client's request. The hook checks the tool name,
  decoded arguments and request metadata before the handler runs. The
  [loopback test](../integration/optional/test_fastmcp.py) verifies zero
  connections to the handler's HTTP target for a denied 1 MiB request.
  The near miss reaches that target once. For zero bytes to the MCP server
  itself, enforce the policy on the client or at an earlier gateway.
- After execution, the hook builds a new result with masked text, structured
  content and metadata. Errors, unsupported content and remaining matches
  return a generic tool error. A denied result cannot undo a side effect.
  The tests include three concurrent Streamable HTTP clients.
- Background task submissions and calls without an MCP request context are
  rejected. This hook covers foreground tool calls only. Resources, prompts,
  progress messages and server logs require separate controls. FastMCP can
  log a handler exception before middleware receives it. Keep private values
  out of exceptions and apply a log filter. The host owns transport limits,
  authentication and duplicate keys already lost during protocol decoding.
