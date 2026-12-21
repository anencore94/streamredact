# Changelog

Versions follow [Semantic Versioning](https://semver.org/). Before 1.0, a minor release may change public APIs; each change is listed here. Python and Rust share a version from 0.2.0.

## StreamRedact 0.3.0 — 2026-12-21

- **Streaming JSON.** Select up to 128 compatible string paths and apply an optional sibling condition. Rust and Python expose the filter directly. The native Go binding is available from the tagged source. [Examples and limits](docs/json-stream.md).
- **ContextForge.** Install `streamredact[contextforge]==0.3.0` to block prohibited tool arguments before dispatch and mask text results, structured content and metadata. The plugin is opt-in.
- **MCP relay.** Build the native Go handler or loopback CLI from source. The relay holds requests before dispatch, sanitizes JSON and SSE replies, and optionally isolates sessions. It has a 16 MiB message limit and does not resume SSE streams. [Deployment guide](docs/mcp-gateway.md).
- **Examples and tests.** Try [image and audio redaction](docs/json-and-media.md) and compare [gateway measurements](benchmarks/mcp/README.md). Media processing requires separate dependencies.

## StreamRedact 0.2.2 — 2026-12-17

- **LiteLLM request masking.** Version 0.2.2 masks matches beyond the first 1,000 in a field. The reporting cap still applies to scan findings. If you use PyPI 0.2.1, keep the default block action for dense fields and [check the installed masker](integration/gateways.md#check-the-installed-request-masker) before switching.
- **Python and CLI.** Run the CLI with `python -m streamredact`, validate a redaction policy with `redact --check` and load it in Python with `load_redaction_policy`. The [iterator examples](bindings/python/README.md#filter-an-iterable) cover synchronous and asynchronous streams.
- **Rust.** [`copy_from`](docs/stream-redaction.md) filters one blocking reader through EOF. Use a whole-request decision if a denial must send zero bytes.
- **Examples.** Both introductory CLI commands now preserve seven-digit near misses, matching the Python example.

## StreamRedact 0.2.1 — 2026-12-16

Documentation release. The Python package opens with a split-read example. The human and coding agent guides distinguish streaming output from pre-dispatch blocking. No engine or API changes.

## StreamRedact 0.2.0 — 2026-12-16

First release under the new name. See the [migration notes](README.md#migrating-from-stream-dlp-020). Entries below describe the original stream-dlp releases.

## stream-dlp 0.2.0 — 2026-12-16

The first release for coding agents and multi-protocol gateways. 0.1.x covered single-field scans and the LiteLLM Chat pre-call hook.

### Added

- Optional replacement and counted deletion, Rust `PendingOutput` and `Policy::from_rules`.
- Per-request adjacent tool result inspection across the three unified LiteLLM routes, evidence bundle digests and offline LiteLLM validation.
- Dedicated proxy stream limits, approval expiry, mandatory Ed25519 verification in approval mode and synced audit files.
- Synthetic three-route LiteLLM rollout and restore checks with separate request and reply controls.

- **Streaming deletion.** Remove matched byte ranges with Rust, Python `Redactor` or `streamredact redact`. Reuse one compiled policy across independent fields. See the [byte lab](docs/stream-lab.md) and [runnable examples](examples/streaming/recipes.py).

- **Built-in presets.** `secrets` (14 vendor-prefixed keys, tokens, private key headers and JWTs) and `pii-kr` (resident registration, mobile, driver licence and Luhn-checked card numbers) in the Rust core as `streamredact::presets`. Policies select them with `dlp_presets` in Python, LiteLLM, the standalone gateway, the tool hook and the Go and JavaScript engines. See [docs/presets.md](docs/presets.md).
- **Offline evaluation.** `streamredact evaluate --demo` replays eight synthetic cases. [Evaluate a local policy](docs/pilot.md) on labeled calls, results or Chat transcripts and gate CI on misses and false alarms.
- **`streamredact` command.** `streamredact scan` checks files, directories or standard input and reports rule, line, column and byte range without printing the matched bytes. `streamredact presets` lists the rules. Exit status 1 means findings.
- **`StreamRedactGuardrail` for LiteLLM.** Implements the unified `apply_guardrail` interface, so requests and replies are checked on Chat Completions, Anthropic Messages and Responses, including streams. Streams are withheld until the verdict. `dlp_action: mask` redacts request matches.
- **Coding agent protection.** `AgentPolicy` checks tool arguments before dispatch and tool results before they enter model context. `CodeIndex` finds whitespace-insensitive excerpts of protected source; `RenameIndex` finds consistently renamed excerpts.
- **Tool hooks** for Claude Code, Codex CLI and Pi (`streamredact-tool-hook`).
- **Cross-turn checks** with bounded history and signal groups.
- **Precision controls**: opt-in Luhn validation (`dlp_luhn`), normalization and signal combinations.
- **Gateways and protocols**: the `streamredact-gateway` front proxy for LiteLLM and Bifrost, Responses and Anthropic Messages routes, an optional Chat output guard and private Python and Rust hooks.
- **Go and JavaScript**: an embedded WebAssembly engine and an opt-in native cgo backend, with Bifrost and kagent integrations, an MCP guard and an Agent Substrate Envoy header processor.
- **Verification**: labeled preset tests, randomized properties comparing the fast matchers with the reference matcher and chunked with whole input, two cargo-fuzz targets in CI and live LiteLLM proxy tests for all three routes.
- [SECURITY.md](SECURITY.md) and a [threat model](docs/threat-model.md).

### Changed

- Configuring `dlp_presets` disables the synthetic `DEMO-` default rules that apply when no rules are given.
- The Rust crate and the Python package both use version `0.2.0`.

### Limitations

- Presets are format rules, not a complete secret scanner. Measure false alarms and misses on representative traffic before enforcing them.
- `StreamRedactGuardrail` relies on LiteLLM's text extraction; content LiteLLM does not extract, such as images and files, is not checked.
- Policies are compiled at startup. Restart the process to change rules.

## 0.1.4rc1 — 2026-11-18

- Inspect Chat Completions during upload with bounded spooling and release the request only after the final verdict. Shared LiteLLM policy for the ingress and the hook.

## 0.1.3 — 2026-11-18

- Incremental `push`/`finish` scans in Python, verified from PyPI wheels on macOS arm64 and Linux x86_64.

## Rust 0.1.1, Python 0.1.2 — 2026-11-18

- First release: Rust streaming scanner with bounded regexes and keyword proximity, and a LiteLLM Chat pre-call adapter. MIT license.
