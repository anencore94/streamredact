# Redact JSON in flight

A proxy already has UTF-8 JSON on the wire. It needs to hide a ticket in each message but preserve the original audit field, whitespace, number spelling and escapes. The Rust adapter validates JSON syntax and decodes selected text as it arrives. It never builds an object tree or serializes the document again.

**Available since 0.3.0.** Use the Rust crate, the Python wheel or the native Go binding from the tagged source. Existing gateway policies stay unchanged.

## Try the filter

From the repository root, inspect the plan, then send one document through stdin.

```sh
cargo run --locked --release --example json_stream -- --explain
printf '%s\n' '{"messages":[{"content":"ticket DEMO\u002D123456 closed"}], "audit":"DEMO-123456","cost":1.00}' | cargo run --locked --release --example json_stream
```

Expect this stdout and one replacement reported on stderr.

```json
{"messages":[{"content":"ticket [ID] closed"}], "audit":"DEMO-123456","cost":1.00}
```

The audit field is deliberately outside the selector. A match count of zero is not proof that sensitive data is absent.

## Integrate

```rust
use streamredact::Policy;

let policy = Policy::compile(&[r"DEMO-[0-9]{6}\b"], &[])?;
let plan = policy.json_path("$.messages[*].content", "[ID]")?;
let mut input = &br#"{"messages":[{"content":"DEMO-123456"}]}"#[..];
let mut output = Vec::new();
let report = plan.redact_json_stream(&mut input, &mut output)?;
assert_eq!(report.fields, 1);
assert_eq!(report.replacements, 1);
assert_eq!(output, br#"{"messages":[{"content":"[ID]"}]}"#);
```

Use a buffered writer for an actual file or socket and check the final flush. The [CLI example](../examples/json_stream.rs) streams directly. Frame one document per call, for example with a length-limited reader that also checks for premature EOF. Waiting for EOF on a persistent connection can stall.

## Choose the policy before writing

| Requirement | Execution |
| --- | --- |
| Plain bytes, already decoded | Use the [byte redactor](stream-redaction.md) without JSON processing. |
| One or more known string paths | Compile a JSON plan once and reuse it across documents. Use an empty replacement to delete. |
| Only messages whose role is user | Use the bounded sibling condition below. For richer predicates, use a [field-aware hook](private-hooks.md). |
| No bytes released on denial, malformed input or a missing field | Hold the entire bounded request until validation and the policy decision succeed. Never retry a failed stream on a live sink. |

## Select several paths

Use `policy.json_paths(&["$.messages[*].content", "$.messages[*].name", "$.audit.tag"], "[ID]")?` to apply one policy in a single pass. The plan shares prefixes and compares decoded key fragments without buffering the whole key. Declare 1–128 distinct paths. Duplicate paths, a field and its descendant, or a prefix used as both array and object are rejected at construction. Counts include all selected fields.

## Match a sibling even when it appears last

A chat relay should mask the user’s content and preserve assistant messages byte for byte. Attach an exact, case-sensitive condition to the plan.

```rust
let plan = policy.json_paths(&["$.messages[*].content", "$.messages[*].name"], "[ID]")?
    .when_sibling_eq("role", "user", 64 * 1024)?;
assert_eq!(plan.object_limit(), Some(65536));
```

Each selected parent object must contain exactly one string role. Key and value comparisons use decoded text. Missing, duplicate or non-string roles and objects exceeding the configured wire byte limit fail. Objects that do not match pass through unchanged. The limit includes the braces. Only the current object is held, which can mean the whole document for root properties. Earlier output is irreversible. Targets must be object properties, and a target cannot double as the condition key. Nested target sets within a guarded object are rejected. This checks a field in the input, not the authenticated identity of a caller.

**Selector.** Use `$` for a root string, ASCII identifiers such as `.messages` and `[*]` for every array element. The maximum nesting depth is 64. Every duplicate key is visited. Absent keys and empty arrays select nothing. Wrong types on the selected path, including null, are errors. This selector does not recursively inspect JSON encoded inside a string. Keep strict schema and duplicate-key checks at trust boundaries that require them.

**Bytes.** Each selected string is independent. Rules see decoded UTF-8 with no normalization. A rule cutting through a UTF-8 scalar fails the transform. The marker is JSON-escaped once. Unmodified regions keep their exact input spelling, including surrogate pairs and escaped keys. Output length can change. Recompute framing, lengths and integrity metadata as needed.

**Buffering.** The example reports a maximum 11-byte match and an 8,192-byte staging threshold. A push into the staging buffer can add up to 8,192 bytes, so decoded storage stays below 16 KiB of live data. Escaped windows additionally retain wire spellings and an offset map. Parser depth, allocator capacity and caller I/O buffers cost extra. For small incoming reads, try `plan.with_batch_bytes(64)?` to release settled bytes sooner. The minimum threshold is maximum match width plus five. Short strings can wait until the closing quote.

**Errors.** Invalid syntax, bad Unicode, excess depth and I/O errors stop processing. A prefix can already have left the process. Discard partial files and do not forward the original on failure. This API does not implement a block verdict.

[Correctness tests](../tests/json_stream.rs) · [Comparison with serde_json and memory measurements](../benchmarks/json-stream/README.md)

## Python binary streams

Install with `python -m pip install streamredact==0.4.0`. The Rust extension drives blocking binary file objects incrementally. Pass paths as a sequence. Omit `when` for unconditional filtering.

```python
from io import BytesIO
from streamredact import Scanner

source = BytesIO(b'{"messages":[{"content":"DEMO-123456","role":"user"}]}')
sink = BytesIO()
scanner = Scanner([r"DEMO-[0-9]{6}\b"])
counts = scanner.redact_json(source, sink, ["$.messages[*].content"],
                             replacement="[ID]", when=("role", "user", 65536))
assert counts == (1, 1)
assert sink.getvalue() == b'{"messages":[{"content":"[ID]","role":"user"}]}'
```

Only a successful return completes the document. Flush your sink and discard partial files after errors. A live sink can observe earlier bytes. The caller must enforce framing and authorization before dispatch. [Installed wheel tests](../integration/optional/test_json_stream.py) exercise partial I/O and cancellation by a failing sink.

## Go readers and writers

The [native Go adapter](go-native.md#mask-a-json-stream) supports the same paths, sibling condition and replacement counts. Its reader and writer callbacks run synchronously. The WASM engine does not expose this interface.
