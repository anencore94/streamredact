# StreamRedact

**Redact sensitive bytes before they leave your stream.**

Inspect the last trusted version of a message in an agent, gateway or log exporter. If you have a decoded field, filter it before encoding. If you have a JSON body, mask selected strings before compression and transport without rebuilding the document.

In a [Rust benchmark](https://github.com/anencore94/streamredact/blob/main/benchmarks/json-stream/README.md) on Apple M2, masking one late match in a 1 MiB decoded field took 0.295 ms versus 0.638 ms for a serde_json round trip with 8 KiB stream reads. With one match every 16 bytes the advantage narrowed to 1.04×. These are synthetic in-memory measurements. [Choose an integration point and test the receiver](https://github.com/anencore94/streamredact/blob/main/docs/egress.md).

Remove sensitive bytes from a stream even when a match spans multiple reads. Compile a policy once and create a redactor per logical field. The matcher retains a bounded suffix between chunks. Streaming deletion and replacement can release earlier bytes. For zero provider bytes on denial, buffer the entire request and scan before sending.

## Try it in a new project

Use Rust 1.85 or newer. To experiment without installing Rust, [open the browser demo](https://anencore94.github.io/streamredact/) and choose **Replace**.

```sh
cargo new --bin redact-example
cd redact-example
cargo add streamredact@0.4.0
```

Replace `src/main.rs` with this complete program. Run `cargo run --quiet` to print `ticket [ID] closed`.

```rust
use std::sync::Arc;
use streamredact::Policy;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let policy = Arc::new(Policy::compile(&[r"DEMO-[0-9]{6}\b"], &[])?);
    let mut stream = policy.replacer_shared(b"[ID]");
    let mut out = Vec::new();
    stream.push(b"ticket DEMO-12", &mut out)?;
    stream.push(b"3456 closed", &mut out)?;
    let count = stream.finish(&mut out)?;
    assert_eq!(count, 1);
    assert_eq!(out, b"ticket [ID] closed");
    println!("{}", std::str::from_utf8(&out)?);
    Ok(())
}
```

The empty slice in `Policy::compile` means no proximity rules. The regex ignores ASCII case by default. Its trailing `\b` leaves `DEMO-1234567` intact. Call `finish` once to release the tail and get the number of replaced groups.

- **Delete** with `policy.redactor()`. Its `finish` returns `()` on success, so omit the count assertion. The output becomes `ticket  closed`.
- **Complete fields** in 0.4.0 can use `let count = policy.replace_field(input, b"[ID]", &mut out)?;` with a borrowed byte slice. Adjacent matches get separate markers. Overlaps share one. Check staged output before forwarding if the policy also applies to the replacement text.
- **Replace** with `policy.replacer_shared(b"[ID]")` as above. Clone the `Arc` to share the compiled policy and start a fresh stream for each field.
- **Block** with `policy.scan()`. Hold the complete request until every field passes. Only then connect and send. A streaming writer cannot recall earlier output.

Decode structured fields before inspection and re-encode them for transport. Keep binary output as bytes unless the destination requires valid text.

[API documentation](https://docs.rs/streamredact) · [Python and CLI](https://pypi.org/project/streamredact/) · MIT

Migrating from stream-dlp 0.2.0? Change the dependency to `streamredact` and replace `stream_dlp::` imports with `streamredact::`.

## Contact and financial data in 0.4.0

Use `let rules = streamredact::presets::expand(&["pii-global", "finance"], &[])?;`
and compile once with `let policy = streamredact::Policy::from_rules(&rules)?;`.
Start a new scan for each logical field. The presets recognize common formats
and apply a Luhn check to payment cards. They can miss valid identifiers or flag
unrelated text. Test [positive and near-miss cases](https://github.com/anencore94/streamredact/blob/v0.4.0/docs/presets.md)
before blocking traffic.

## JSON stream filtering since 0.3.0

Select multiple JSON string paths and optionally match a sibling field. The filter decodes escapes on selected strings and preserves untouched bytes. Discard partial output on failure. For zero upstream bytes on denial, inspect the full request before dispatch. See the [JSON guide](https://github.com/anencore94/streamredact/blob/v0.4.0/docs/json-stream.md).
