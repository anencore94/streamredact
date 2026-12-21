# Intercept decoded MCP tool calls

Development checkout. This in-process adapter implements a narrow subset of
the [experimental SEP-2624 proposal](https://github.com/modelcontextprotocol/experimental-ext-interceptors/blob/main/docs/sep.md).
It has no dependency on CPEX, LiteLLM or an MCP SDK. It does not negotiate
capabilities, serve a transport or implement a full interceptor host.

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
scan independent fields. They cannot detect a value split over distinct fields.

Keep LiteLLM 1.113.0 and CPEX 0.1.4 in separate environments because they
require incompatible versions of rich. Use the [ContextForge plugin](mcp-gateway.md)
inside a compatible gateway. For raw JSON and SSE use the native Go relay.

Run `python -I integration/optional/test_interceptors.py` against the installed
wheel. Four handler tests passed on Python 3.12, alongside four CPEX tests and
eight live LiteLLM tests in separate environments. External SEP host
interoperability remains unverified. See the [hook measurements](../benchmarks/mcp/README.md#decoded-hook-comparison).
