# Delete matches from a stream

A log forwarder needs to release ordinary bytes while withholding matching fields, even if a record is split inside an identifier. Compile one Rust `Policy`, create a `Redactor` for each decoded field, and send every chunk to `push`. Call `finish` at the field boundary. Pass the same writer to every call.

```rust
use streamredact::Policy;
let p = Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[])?;
let mut output = Vec::new();
let mut r = p.redactor();
r.push(b"completed DEM", &mut output)?;
r.push(b"O-123456 at noon", &mut output)?;
r.finish(&mut output)?;
assert_eq!(output, b"completed  at noon");
```

## Try a split ID with httpx-sse

A UI receives `ticket DEMO-12` and `3456 closed` as separate text events. A regex applied to each event misses the ID. If you already buffer the entire response, a single regex on the joined text works too. Use a stream filter when you need to send settled bytes before the response ends.

Use a fresh Python 3.10+ environment. From the repository root, run the [local example](../examples/streaming/sse_text.py). You can also save that single file as `sse_text.py` and run `python -I sse_text.py` after installing the dependencies.

```sh
python -m pip install streamredact==0.3.0 httpx==0.28.1 httpx-sse==0.4.3
python -I examples/streaming/sse_text.py
```

```text
Per-event regex: ticket DEMO-123456 closed
StreamRedact:    ticket [ID] closed
Per-event regex: ticket DEMO-1234567 closed
StreamRedact:    ticket DEMO-1234567 closed
```

The second run adds a seventh digit. Both filters preserve it because the rule requires a word boundary after six digits. Only print the baseline with synthetic inputs. The [tests](../integration/optional/test_sse_text.py) exercise splits inside UTF-8 and CRLF, independent responses, HTTP errors and interrupted input. Run `python -I integration/optional/test_sse_text.py` to repeat them.

The example uses [httpx-sse](https://github.com/florimondmanca/httpx-sse) with an in-memory HTTP transport and a synthetic JSON schema. Check the HTTP status before consuming any events. In your application, adapt `text_deltas` to your event schema. Keep one filter per logical field and send only the bytes from `filtered`. Decode incrementally for a text UI. A disconnect can leave earlier output visible. To withhold an entire request, [check before dispatch](#block-before-async-dispatch).

## Filter a buffered reader

When EOF marks the end of one field, use `copy_from` with a Rust `BufRead` and a `Write`. This API is available in 0.3.0. For crates.io 0.2.1 use the `push` and `finish` loop above.

Run the [stdin example](../examples/filter.rs) from the repository root.

```sh
printf 'ticket DEMO-123456 closed\n' | cargo run --quiet --release --locked --example filter
```

Standard output contains `ticket [ID] closed`. Standard error reports `groups=1`. The example buffers writes for throughput. For a long-lived stream, choose a flush strategy appropriate for your sink.

- `policy.redactor().copy_from(&mut reader, &mut writer)?` deletes matches. For a marker, use `policy.replacer_shared(b"[ID]").copy_from(&mut reader, &mut writer)?` with an `Arc<Policy>`.
- Both methods consume the stream and finish at EOF. Pass the same writer if you already pushed a prefix. The marker count includes that prefix. Flush the writer yourself.
- Interrupted reads retry. Other read errors stop without treating the pending suffix as complete. After any error, discard the stream. Earlier output may already have reached the sink.
- Use a fresh stream per logical field. Keep the full request buffered for block decisions that require zero provider bytes on denial.

The [buffered input tests](../tests/buffered.rs) exercise different reader capacities, early failures, an incomplete suffix and an allowed seven-digit ID.

## Filter a gzip log with flate2

A support engineer needs a copy of a compressed log with ticket IDs removed. For a small file, decompressing it and replacing matches in memory is simpler. For a large log, the [Rust filter](../examples/streaming/gzip_log.rs) reads from stdin and writes a new gzip stream without storing a decompressed file.

Try two gzip members that make up **one logical log**. From the repository root with Rust 1.85+ and gzip installed, run these commands in Bash.

```bash
set -o pipefail
demo=$(mktemp -d)
cargo new --quiet --vcs none "$demo/log-filter"
cp examples/streaming/gzip_log.rs "$demo/log-filter/src/main.rs"
(
  cd "$demo/log-filter" || exit 1
  cargo add -q streamredact@=0.3.0 flate2@=1.1.11 || exit 1
  { printf 'ticket DEMO-12' | gzip -c; printf '3456 closed\n' | gzip -c; } | cargo run --quiet | gzip -dc
)
```

Expect `ticket [ID] closed` on stdout and `groups=1` on stderr. Change `3456` to `34567` to keep the original seven-digit ID. The example project stays under `$demo`.

[MultiGzDecoder](https://docs.rs/flate2/1.1.11/flate2/read/struct.MultiGzDecoder.html) reads both members. One filter spans their boundary, so it sees the full ID. Separate files need separate filters. The output combines the members and drops the original gzip headers. Only text matching the configured rule is replaced. This example does not parse archives or structured logs.

Write to a temporary destination and share it only on success. A truncated final member or write failure can leave partial output. The [test](../integration/optional/test_rust_quickstarts.py) checks every member split, a clean log and a truncated input. Run `python3 -I integration/optional/test_rust_quickstarts.py -v` to reproduce it.

## Contract

- For each rule and original byte offset, use the match chosen by the regex at that start, including greediness and alternative order. Delete the union of these ranges, so a second overlapping rule can extend a deletion. Only original bytes are inspected. Deletion can join unrelated fragments into new text.
- A rule matching a bounded expression, a proximity pair or a checksum-validated number participates in deletion. Standalone code and rename indexes and normalized comparison views have separate APIs. Never use offsets from a normalized view to edit original data.
- One push can write multiple slices or none. Retained data between calls is bounded by the maximum match width plus one original byte for word boundaries. Release depends on input progress. Callers own backpressure and framing. A write error is terminal and previous writes cannot be recalled. Finish does not flush the sink.
- The output is arbitrary bytes. Decode and re-encode structured fields outside the engine. For an all-or-nothing decision, keep the existing whole-request hold and `Policy::scan` path. A streaming writer cannot guarantee zero total bytes on a later denial.

## When bytes leave the stream

Let `W` be the largest possible match in the policy. With no other information, a start is safe to decide once `W` bytes and the next byte for a possible word boundary are available. A short push can join the entire new fragment to the previous tail. For larger inputs only a prefix is copied. The stream reserves `(W + 1) + max(384, W + 1)` scratch bytes once. For a 12-byte rule the reservation grows from 26 to 397 bytes and at most 13 original bytes remain pending. On a 64-bit build with 56 bytes of inline state, a 1,024-byte rule needs 2,106 bytes including scratch and can retain 1,025 original bytes between calls.

If every rule requires one of a few literal bytes at a known offset, the engine can emit earlier when those bytes are absent. Short, compatible ASCII keys and bounded decimal suffixes can also use a packed lookup followed by exact verification. Other patterns use the policy matcher. A long chunk with many matches can make many writes. Use a buffered writer for a socket or file.

Keep removal and denial separate. A service requiring a final block decision must withhold the complete request, including any rewritten bytes, until approval. The Rust deletion API is opt-in and leaves the HTTP adapters' existing block behavior intact.

## Dense fixed-width regexes

The redactor can compile equal-width byte expressions with alternatives, bounded exact repetitions and disjoint character classes into per-position lookup tables. A bitmap stores the accepted combinations. For example, `(?:AB|CD)[:;][0-9]{2}` can delete `AB:12` and `CD;34` while preserving `AD:12`. Each candidate is checked against the complete combination and applicable ASCII word boundaries. The original block scanner is unchanged.

The plan accepts at most 16 positions, 512 expanded alternatives and a 16-bit combination index. It needs a position with one or two possible bytes. Incompatible rules, ambiguous classes, varying widths and checksums keep the existing matching paths. The lookup tables are shared by streams. Each scan uses a temporary batch of up to 32 candidate offsets on the stack. No offset is retained after that scan. On little-endian AArch64 with NEON, the screen processes 64 starts together. An eight-byte implementation and a scalar tail cover shorter ranges and other machines.

### CPU profile

The [general workload](../benchmarks/redact/src/main.rs) uses alternatives, character classes and repetition. A focused local runner repeated the same `Fixture::make("general", 64, "dense")` and `Engine::run` in batches of eight for 4.2 seconds with 4 KiB chunks and a reused output vector, then compared the output with the fixture. macOS `sample` recorded the main thread at 1 ms intervals for three seconds on an M2. These are leaf samples, not exclusive stage timings.

| Build | Samples | Most common leaf functions | Throughput during sampling |
| --- | ---: | --- | ---: |
| Initial redactor optimizations at `4b3b404` | 2,212 | Teddy candidate search 1,150, forward and reverse regex searches 373, memmove 200 | 0.65 GiB/s |
| Batched column verification | 2,292 | Column emission and verification 1,884, memmove 287 | 6.90 GiB/s |

The [redaction tests](../tests/redact.rs) compare candidate order against scalar filtering and final output against independent whole-field regex searches. Use the full benchmark for unsampled comparisons.

## Negative matches and noisy logs

For short decimal identifiers, the redactor can discard a candidate if the required digit is already known to be invalid or the initial letter is wrong. A candidate with an incomplete ending still waits for more input. This lets a small chunk following an almost-matching identifier skip the join buffer. Long stretches of punctuation use the same two-position screen as the regex plan. The full verifier still decides every deletion.

On AArch64 with NEON, long single-byte probes compare 256 bytes per iteration. Other platforms and short tails use the portable byte search. The redaction tests include a marker shifted through every lane and valid IDs immediately following dense near misses. Large fragments with repeated delimiters are filtered in batches by checking the delimiter and a second mandatory position. A valid match crossing the last lane or the next chunk still reaches the exact matcher.

## Short fragments

Consider a log forwarder receiving 256 bytes per read. A marker may start in the previous read and another may start in the middle of the current one. The redactor can resolve both in one pass. It never waits to assemble a larger batch.

On little-endian AArch64 with NEON, a fragment of 16–32 bytes or one to six complete 64-byte blocks can use exact trigger positions. For a 16–32 byte read the first and last vectors can overlap. Combining the two bitmaps at their original offsets visits each candidate only once. If the previous tail ends just before the required trigger, the scan runs directly on the incoming bytes. With a full tail, the scan starts inside the joined buffer. The redactor stores up to 32 positions as 16-bit offsets into the fragment and sends them to the existing key or column verifier. When a late candidate still needs context, the redactor settles earlier starts and retains a full tail. A 33rd position, a trigger table collision or a read too short to settle any start sends the original bytes to the normal scanner before any writes. Other chunk sizes and platforms also use the portable join. Decimal runs of up to eight digits can be checked with integer operations on independent byte lanes.

The log tests cover every trigger position for reads of 16 through 32 bytes and switch repeatedly between one-byte, short and large reads. Coverage includes arbitrary byte values in decimal runs, changing chunk sizes, overlapping matches, incomplete suffixes and writer failure after partial output.

### Consecutive 32-byte reads

A log forwarder that receives 32 bytes per call can release the safe prefix on each call, even if an ID straddles two reads. On little-endian AArch64 with NEON, policies with one to four distinct trigger bytes at the same offset below eight can use a precomputed lookup table. The low nibbles must be distinct. The scan compares all 32 original bytes and returns a bitmap of candidate locations. Verification still uses the full key or the compiled regex columns.

For nonzero offsets, the redactor reuses 40 bytes of its existing allocation. Only the prefix through the preceding context and pending bytes is live between calls. A change of read size, multiple possible matches, or missing right context can hand the original suffix back to the regular scanner. For a literal starting with its trigger, a single late start can be saved and checked directly on the next read. If that read contains no other trigger, the redactor can release all remaining settled bytes immediately. No call waits to collect a batch of reads.

The [public API tests](../tests/redact.rs) move matches through every lane, switch from 32 bytes to other read sizes, and test an output failure while the window is active. The literal test checks every width from one to eight, valid and invalid completions and end of field before the next read.

## Clean reads and log traffic

A forwarder reading a quiet stream should avoid repeated small writes. For a short, clean read with up to seven pending bytes plus left context, the writer can receive the settled bytes in one call. The next read still sees the exact original suffix. A one-byte read can advance that suffix in place. For four to eight pending bytes, the redactor reads both ends of the old suffix before shifting them. This preserves the left context used by word boundaries even when the two reads overlap.

For large clean reads with three or four possible separators, the little-endian AArch64 NEON path can reuse the fixed policy's lookup table. It scans 256 bytes per iteration, compares full byte values and checks the remaining bytes separately. If two separators have the same low nibble, the scanner uses the regular search. The `wide_clean_reads_detect_each_separator_at_block_edges` test compares both paths with the whole-field oracle.

A character class may allow two separators while another position in the pattern requires one exact byte. The compiler selects a probe for large reads once per policy. It can use the single mandatory byte to rule out a clean read. A switch between probes is safe only when the undecided tail is short enough, or the regular scanner handles the join. The short scanner can reject a batch of false candidates when every one has an invalid required digit. For a fixed decimal run followed by a required ASCII letter or underscore, the scanner also checks whether the byte after the digits could belong to that class. For reads up to 32 bytes it can also reject a candidate by its initial letter. Missing input alone never rules out a candidate.

For clean reads of at least 256 bytes, the redactor writes any pending prefix separately and then forwards the settled part of the incoming slice. This avoids copying a whole clean chunk through the join buffer. Use a buffered writer if a second write would mean another system call. A failure in either write permanently stops the stream.

The `clean_reads_and_punctuation_bursts_preserve_left_context` integration test moves a marker through each split next to a word, a space or a non-ASCII byte. It also checks read sizes from one to 1,024 bytes. The `punctuation_bursts_keep_valid_suffixes_across_the_candidate_limit` test places valid IDs in positions 31, 32 and 33, including across read boundaries.

## Packed keys and large logs

When multiple packed keys land in the same slot the compiler tries up to 64 other multipliers. It installs a replacement only when all distinct keys fit without collisions. Otherwise it keeps the original table and linear probing. Every lookup still compares the complete key. The extra table exists only during compilation. A log router can compile 128 prefixes with several separators and remove matching IDs while retaining records with a different separator or an invalid suffix. The [mixed prefix test](../tests/redact.rs) checks every prefix against independent regex searches across eight read sizes.

For a long log containing frequent punctuation, the first candidate can indicate whether a second mandatory byte would rule out false matches cheaply. The choice between one-byte search and the two-column filter affects the amount of work. Both paths check every surviving start. Short tails that fit in a machine word share the same copy routine for matching and clean reads.

The packed-key test exercises 16, 64 and 128 rules on both sides of the short read cutoff and compares the output with independent searches over the original field.

The column verifier checks widths from 8 through 16 in fixed groups. It can read the same position twice because combining its code with itself leaves the result unchanged. The `column_windows_validate_every_position_and_alternative` test corrupts each byte in turn and checks that mixing two alternatives cannot produce a match. It also covers shorter widths and reads from 8 to 1,024 bytes.

## Reproduce

To verify the package as a Rust consumer, run these commands from the extracted candidate crate with Rust 1.85.0.

```sh
cargo test --locked --release --all-targets
cargo test --locked --release --doc
cargo run --locked --release --example redact_streams
```

The candidate passed 85 unit and integration tests and seven documentation tests. The example verified 1,000 independent fields. For a focused run, `cargo test --locked --release --lib --test redact` selects four unit tests and 38 redaction tests. They cover split points, greedy expressions, binary data, overlapping matches, errors and independent whole-field comparisons.

See the [32-byte comparison and longer checks](../benchmarks/results/redact-32/README.md) for all 415 cases and individual run variation. See the [earlier comparison and profiles](../benchmarks/results/redact-small/README.md) for the effect of short reads, repeated delimiters and chunk size. Run `cargo run --release --locked --manifest-path benchmarks/redact/Cargo.toml --features pcre2 -- --full` to compare equivalent output on literals, fixed and variable IDs and mixed regexes. See the [256-byte results and reproduction steps](../benchmarks/results/redact-256/README.md), the [previous comparison](../benchmarks/results/redact-followup/README.md) and the [original baseline](../benchmarks/results/stream-redaction/README.md) for engine versions, per-workload results and the distinction between push latency and throughput.

## Python and command-line use

A forwarder can run `streamredact redact --pattern 'DEMO-[0-9]{6}'` on a binary pipe. Treat stdin as one field. To keep separate messages independent, create a fresh `Redactor` for each message. Use [the Python API](../bindings/python/README.md#filter-a-byte-stream) or run `python -I examples/streaming/recipes.py` after installing the wheel. The five examples cover binary logs, model text deltas, a JSON tool message, trace attributes and a whole-field dispatch decision. Use an incremental decoder for text output. A byte regex can cut a multi-byte character.

With the candidate wheel installed, `python -I integration/test_stream_filter.py -v` passed eight scenarios including a marker across a 64 KiB read boundary. All five recipe checks passed.

## Visible markers and framed data

```python
from streamredact import Scanner
policy = Scanner(patterns=["DEMO-[0-9]{6}"], presets=["pii-kr"])
r = policy.redactor(replacement=b"[ID]")
assert r.push(memoryview(b"DEMO-12")) + r.push(b"3456") + r.finish() == b"[ID]"
assert (r.replacements, r.retained_bytes) == (1, 0)
```

Rust callers use `Arc<Policy>::replacer_shared` via `policy.replacer_shared(b"[ID]")`. Overlapping matches yield one literal marker, adjacent matches yield separate markers. Output is never rescanned. Python markers take up to 128 bytes. Buffer inputs such as bytearrays are copied before scanning. Omitting the marker keeps the optimized deletion path and returns `None` for the replacement count. Deletion benchmark results apply only to that path.

See [shared Rust streams](../examples/redact_streams.rs) and [length and CRC32 framing](../examples/streaming/frames.py). For async sinks, push into a reusable Vec, await write_all and clear the Vec before reading more. Drain finish the same way. Abort the field on write failure. Decode protocol fields before filtering and rebuild lengths and checksums afterward. Earlier writes cannot be recalled. Hold the whole request for zero-byte denial.

## Block before async dispatch

For one plain byte field arriving in chunks, use the [async dispatch example](../examples/streaming/async_dispatch.py).
From a checkout with Python 3.10+ and StreamRedact 0.3.0 installed, run
`python -I examples/streaming/async_dispatch.py`. The example records calls locally.

```text
Denied 0 calls, 0 bytes
Allowed 1 call, 19 bytes
```

Pass an async iterable of immutable bytes, a reusable scanner and an async
`send(body)` callback. Open the provider connection **inside** that callback.
A match returns `False`. A clean request calls the sender once after EOF and
returns `True` on success. The scanner needs `finish()` to resolve a match
that depends on a word boundary at EOF.

The example limits the accumulated body to 1 MiB by default. Budget for the
incoming chunk and an immutable copy at dispatch too. An oversized body or
input failure stops processing before dispatch. The caller sets read deadlines
and closes the source on early return. A send failure can occur after bytes
leave, so the example propagates it without retrying. For a structured request,
check all required decoded fields before dispatching anything.

## Block or rewrite binary frames

With the published Python 0.3.0 wheel installed, run the [binary example](../examples/streaming/frames.py)
from a checkout. It uses a four-byte big-endian payload length, up to 65,536 payload bytes
and a four-byte big-endian CRC32 of the payload.

```sh
python -I examples/streaming/frames.py
```

The last line reads `Denied frame sent 0 bytes`. Choose the function that fits your protocol.

- `forward_frames(chunks, scanner, send)` treats **one frame as one request**.
  It checks the full payload before calling `send` with the complete frame.
  Use a callback that writes all bytes or raises, such as `socket.sendall`.
  A match raises `PermissionError` before even the length header is sent.
- `filter_frames(chunks, scanner)` yields rewritten frames with an `[ID]` marker,
  updated lengths and new checksums. It starts a fresh redactor for each payload.

Both stop with `ValueError` on truncation, checksum failure or an oversized frame,
including a rewritten payload that grew beyond the limit. Earlier frames may have
been delivered. If a request spans multiple frames, assemble and check the entire
request before sending any of them.

## Pipe a plain binary log in Python

The [log_pipe example](../examples/streaming/recipes.py) reads up to 64 KiB at a
time from a blocking source with `read1`. It treats the entire stream as one
field. Each write must return the number of bytes accepted. A short write
advances only by that count, including when sending the final bytes at EOF.
The caller flushes or closes the sink.

If a read or write fails, stop the pipe. A sink might have already accepted a
prefix. Replaying the chunk can duplicate bytes. For nonblocking I/O, keep
the pending output and offset until the sink becomes writable.
The [pipe tests](../integration/optional/test_quickstarts.py) cover a match
across the 64 KiB boundary, three-byte writes and interrupted transfers.

## Filter JSON Lines logs

From a checkout with Python 3.10 or later, try the [log filter](../examples/streaming/jsonl_logs.py).
It decodes each message before matching, so even an escaped digit counts.

```sh
python -m pip install streamredact==0.3.0
printf '%s\n' '{"level":"info","message":"ticket DEMO-\u003123456 closed"}' | python -I examples/streaming/jsonl_logs.py
```

Expected output

```json
{"level": "info", "message": "ticket [ID] closed"}
```

Each UTF-8 line must contain exactly one `level` (`debug`, `info`, `warning` or `error`)
and one string `message`. Only the message is filtered. The example matches
`DEMO-` case-insensitively followed by six digits and a word boundary.
A final newline is optional. The 64 KiB input limit per line includes line endings.

On malformed, duplicate-key or oversized records the filter stops with exit code 2
and reports the line number on stderr without printing the record. Check the
exit code before using the output. Earlier records have already been sent.
Use blocking pipes. The filter drains each line before reading the next.
If the receiver closes or stalls with a nonblocking write, the filter exits 2.
Discard the incomplete last line. For zero-byte denial, validate the entire
request before forwarding anything.

With PyPI 0.3.0 installed, `python -I integration/optional/test_jsonl_logs.py`
passed five tests on Python 3.10 and 3.12. Three-byte writes preserved the
entire UTF-8 record. Closed and full sockets returned 2 with one diagnostic
under both standard and unbuffered Python output.

## Count deleted groups

Use `Scanner(["abc", "bcd"]).redactor(count=True)` or `Redactor(["abc", "bcd"], count=True)`. After `push(b"abcd")` and `finish()`, the combined output is empty and `replacements` is 1. In Rust use `policy.replacer_shared(b"")` and read the count returned by finish. The general matcher counts overlapping groups. The default fast deletion path still skips counting. Run `python -I benchmarks/stream_counts.py` to compare deletion, counted deletion and markers including Python output assembly on 1 MiB synthetic fields.

```sh
printf 'abc abc' | streamredact redact --pattern abc --count
```

Stdout contains a single space. Stderr reports two groups in JSON after successful completion. For a nonblocking writer, pass a staging Vec to push and finish. Track the offset accepted by the sink and retry only the unsent bytes after readiness. Drain before reading another bounded chunk. Passing a failing writer directly makes the stream terminal, including WouldBlock. Replaying input after a partial write can duplicate output.

### Python CLI pipe behavior on main

Use blocking binary pipes for `streamredact redact`. If a write accepts only part of a chunk, the CLI writes the remaining bytes before reading more input. A stalled read or write stops the command with exit 2 and no success count. Discard incomplete output. A downstream consumer may already have received part of the stream. Use a whole-field decision when a block must release zero bytes.

With the candidate binding and updated CLI, `python -I integration/test_stream_filter.py` passed eight tests on Python 3.10 and 3.12. A sink accepting three bytes per write received all 110 expected bytes, including the marker and final partial ID. A stalled sink stopped the CLI after the first 64 KiB read. The [entry point tests](../integration/optional/test_cli_entrypoints.py) also closed the receiving end of a POSIX pipe. Both the installed command and Python module returned 2 with one diagnostic and no count.

## Nonblocking sinks

`PendingOutput` tracks accepted bytes for a single field. Stage one bounded input chunk with `pending.stage(|buf| field.push(chunk, buf))?`. Call `pending.drain_to(&mut socket)`. On WouldBlock, wait for writable readiness and retry only drain_to. A busy stage returns WouldBlock without calling the closure. Stage `field.finish(buf)` once after the last successful drain and drain the tail too. Flush the socket separately. Other errors end the field. This adapter stores the output of one operation, so size chunks for possible marker expansion. The [1,000-field test](../tests/redact.rs) varies partial writes, interruptions and WouldBlock.

After a completed drain, `PendingOutput` releases allocations larger than 64 KiB.
This limits retained capacity between chunks, not the size of one expanded
output. A staging closure error permanently invalidates that instance.
WouldBlock from the downstream writer remains retryable via `drain_to`.
