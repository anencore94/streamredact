//! Borrow ordered fields from bounded JSON tool payloads. Anything outside this subset goes through
//! the adapter's full JSON decoder, including duplicate keys or unpaired surrogates.
use crate::json_escape::{short_escape, unicode_escape};
use memchr::memchr2;
use std::borrow::Cow;

pub(super) fn whitespace(mut s: &str) -> &str {
    // Skip long runs of a single JSON whitespace byte in padded tool text.
    // Only advance over known ASCII, so every slice remains on a UTF-8 boundary.
    if s.len() >= 32 && matches!(s.as_bytes()[0], b' ' | b'\t' | b'\n' | b'\r') {
        let block = [s.as_bytes()[0]; 32];
        while s.as_bytes().starts_with(&block) {
            s = &s[block.len()..];
        }
    }
    s.trim_start_matches([' ', '\t', '\n', '\r'])
}

const ESCAPE_BLOCK: usize = 96; // divisible by 2, 6 and 12

// Validate the first escape. A block equal to itself
// shifted by that escape's byte width consists of copies of the same
// complete scalar, including both halves of a surrogate pair.
#[inline(never)]
fn escape_run<'a>(input: &'a str, buf: &mut String) -> Option<&'a str> {
    let (ch, width) = if let Some(digits) = input.strip_prefix(r"\u") {
        let (ch, tail) = unicode_escape(digits)?;
        (ch, input.len() - tail.len())
    } else {
        (short_escape(*input.as_bytes().get(1)?)?, 2)
    };
    let bytes = input.as_bytes();
    if bytes.len() < ESCAPE_BLOCK {
        return None;
    }
    if bytes[..width] != bytes[width..2 * width] {
        return mixed_run(input, buf, ch, width);
    }
    if bytes[width..ESCAPE_BLOCK] != bytes[..ESCAPE_BLOCK - width] {
        return None;
    }
    let mut end = ESCAPE_BLOCK;
    while bytes[end..].starts_with(&bytes[..ESCAPE_BLOCK]) {
        end += ESCAPE_BLOCK;
    }
    let unit = ch.encode_utf8(&mut [0; 4]).repeat(ESCAPE_BLOCK / width);
    for _ in 0..end / ESCAPE_BLOCK {
        buf.push_str(&unit);
    }
    Some(&input[end..])
}

// Some tool arguments contain repeated delimited values or log records.
// Prove one whole unit (escape and plain suffix) before copying any runs.
// Equality at the byte level then preserves both JSON and UTF-8 boundaries.
fn mixed_run<'a>(input: &'a str, buf: &mut String, ch: char, width: usize) -> Option<&'a str> {
    let bytes = input.as_bytes();
    let gap = memchr2(b'"', b'\\', &bytes[width..ESCAPE_BLOCK])?;
    let stride = width + gap;
    if gap == 0 || bytes[stride] != b'\\' || bytes[width..stride].iter().any(|&b| b < 0x20) {
        return None;
    }
    let copies = ESCAPE_BLOCK.div_ceil(stride);
    let block = stride * copies;
    let first = bytes.get(..block)?;
    if first[stride..] != first[..block - stride] || !bytes[block..].starts_with(first) {
        return None;
    }
    let mut end = block * 2;
    while bytes[end..].starts_with(first) {
        end += block;
    }
    let chunk = format!("{ch}{}", &input[width..stride]).repeat(copies);
    for _ in 0..end / block {
        buf.push_str(&chunk);
    }
    Some(&input[end..])
}

/// Inspect only a bounded prefix of the first value. This path can deny
/// but never approve. An incomplete escape or unsupported shape just
/// falls back to normal parsing. Never finish the provisional scan.
pub(crate) fn blocked_prefix(policy: &streamredact::Policy, input: &str) -> bool {
    let Some(head) = input.get(..(32 * 1024)) else {
        return false;
    };
    let value = || {
        let key = whitespace(head).strip_prefix('{')?;
        let (_, rest) = string(whitespace(key))?;
        let value = whitespace(whitespace(rest).strip_prefix(':')?);
        let body = value.strip_prefix('"')?;
        // Plain values are cheap to borrow. Probe escaped values only.
        let first = memchr2(b'"', b'\\', body.as_bytes())?;
        if body.as_bytes()[first] == b'"' {
            return None;
        }
        read_string::<true>(value).map(|(text, _)| text)
    };
    value().is_some_and(|text| policy.scan().push(text.as_bytes()).is_some())
}

fn string(input: &str) -> Option<(Cow<'_, str>, &str)> {
    read_string::<false>(input)
}

fn read_string<const PREFIX: bool>(input: &str) -> Option<(Cow<'_, str>, &str)> {
    let mut s = input.strip_prefix('"')?;
    let mut decoded: Option<String> = None;
    loop {
        let end = match memchr2(b'"', b'\\', s.as_bytes()) {
            Some(index) => index,
            None if PREFIX => s.len(),
            None => return None,
        };
        let (span, rest) = s.split_at(end);
        if span
            .as_bytes()
            .iter()
            .copied()
            .min()
            .is_some_and(|b| b < 0x20)
        {
            return None;
        }
        if PREFIX && rest.is_empty() {
            let mut buf = decoded?;
            buf.push_str(span);
            return Some((Cow::Owned(buf), rest));
        }
        if let Some(tail) = rest.strip_prefix('"') {
            let text = match decoded {
                None => Cow::Borrowed(span),
                Some(mut buf) => {
                    buf.push_str(span);
                    Cow::Owned(buf)
                }
            };
            return Some((text, tail));
        }
        s = rest;
        let buf = match &mut decoded {
            Some(buf) => {
                buf.push_str(span);
                buf
            }
            None => {
                // Reserve through the next quote, not the entire remaining object.
                let tail = memchr::memchr(b'"', rest.as_bytes()).unwrap_or(rest.len());
                let mut buf = String::with_capacity(span.len() + tail);
                buf.push_str(span);
                // Probe only the first escape of large strings. Keep the
                // inner loop for mixed escapes and logs free of run checks.
                if rest.len() >= 4 * ESCAPE_BLOCK {
                    s = escape_run(rest, &mut buf).unwrap_or(rest);
                }
                decoded.insert(buf)
            }
        };
        // Consume adjacent escapes without restarting the delimiter search.
        while let Some(code) = s.strip_prefix('\\') {
            if PREFIX && buf.len() >= 16 * 1024 {
                return Some((Cow::Owned(decoded?), s));
            }
            if let Some(digits) = code.strip_prefix('u') {
                let (ch, tail) = unicode_escape(digits)?;
                buf.push(ch);
                s = tail;
                continue;
            }
            buf.push(short_escape(*code.as_bytes().first()?)?);
            s = &code[1..];
            // Copy short ASCII runs directly between adjacent escapes.
            // Leave long or non-ASCII spans to the bulk scanner.
            for _ in 0..8 {
                let byte = *s.as_bytes().first()?;
                if !(0x20..0x80).contains(&byte) || matches!(byte, b'"' | b'\\') {
                    break;
                }
                buf.push(char::from(byte));
                s = &s[1..];
            }
        }
    }
}

// Match the adapter's depth limit. Cap work on large collections before
// falling back to Python, including collections with no string fields.
const MAX_DEPTH: usize = 32;
const MAX_NODES: usize = 256;
const MAX_KEYS: usize = 16;

fn integer(s: &str) -> Option<(&str, &str)> {
    let digits = s.strip_prefix('-').unwrap_or(s);
    let count = digits
        .bytes()
        .take(19)
        .take_while(u8::is_ascii_digit)
        .count();
    if !(1..=18).contains(&count) || (count > 1 && digits.starts_with('0')) {
        return None;
    }
    let (token, tail) = s.split_at(s.len() - digits.len() + count);
    let field = if token == "-0" { "0" } else { token };
    Some((field, tail))
}

#[derive(Debug, PartialEq)]
pub(crate) enum Scalar<'a> {
    Text(Cow<'a, str>),
    Int(i64),
    Decimal(&'a str),
    Object(Box<ToolObject<'a>>),
    Bool(bool),
    Null,
}

// Validate the JSON grammar here but let Python round the original token,
// including the sign of -0.0, just as its default JSON decoder does.
fn decimal<'a>(input: &'a str, mut tail: &'a str) -> Option<(Scalar<'a>, &'a str)> {
    fn digits(s: &str) -> Option<&str> {
        let n = s.bytes().take(33).take_while(u8::is_ascii_digit).count();
        (1..=32).contains(&n).then(|| &s[n..])
    }
    if let Some(rest) = tail.strip_prefix('.') {
        tail = digits(rest)?;
    }
    if let Some(rest) = tail.strip_prefix(['e', 'E']) {
        tail = digits(rest.strip_prefix(['+', '-']).unwrap_or(rest))?;
    }
    let len = input.len() - tail.len();
    (len <= 32).then(|| (Scalar::Decimal(&input[..len]), tail))
}

fn scalar(s: &str) -> Option<(Scalar<'_>, &str)> {
    match s.as_bytes().first()? {
        b'"' => {
            let (text, rest) = string(s)?;
            Some((Scalar::Text(text), rest))
        }
        b'-' | b'0'..=b'9' => {
            let (token, rest) = integer(s)?;
            if rest.starts_with(['.', 'e', 'E']) {
                return decimal(s, rest);
            }
            Some((Scalar::Int(token.parse().ok()?), rest))
        }
        b't' => Some((Scalar::Bool(true), s.strip_prefix("true")?)),
        b'f' => Some((Scalar::Bool(false), s.strip_prefix("false")?)),
        b'n' => Some((Scalar::Null, s.strip_prefix("null")?)),
        _ => None,
    }
}

struct Document<'a> {
    fields: Vec<Cow<'a, str>>,
    nodes: usize,
}

impl<'a> Document<'a> {
    fn value(&mut self, input: &'a str, depth: usize) -> Option<&'a str> {
        if depth > MAX_DEPTH || self.nodes == MAX_NODES {
            return None;
        }
        self.nodes += 1;
        let s = whitespace(input);
        match s.as_bytes().first()? {
            b'"' => {
                let (text, tail) = string(s)?;
                self.fields.push(text);
                Some(tail)
            }
            b'{' => self.object(whitespace(&s[1..]), |doc, value| {
                doc.value(value, depth + 1)
            }),
            b'[' => {
                let mut tail = whitespace(&s[1..]);
                if let Some(rest) = tail.strip_prefix(']') {
                    return Some(rest);
                }
                loop {
                    tail = whitespace(self.value(tail, depth + 1)?);
                    if let Some(rest) = tail.strip_prefix(']') {
                        return Some(rest);
                    }
                    tail = tail.strip_prefix(',')?;
                }
            }
            // Integer text is already canonical except for -0. Limit digits
            // so large integers and floats retain Python's conversion rules.
            b'-' | b'0'..=b'9' => {
                let (field, tail) = integer(s)?;
                self.fields.push(Cow::Borrowed(field));
                Some(tail)
            }
            // Python's field iterator skips booleans and null.
            b't' => s.strip_prefix("true"),
            b'f' => s.strip_prefix("false"),
            b'n' => s.strip_prefix("null"),
            _ => None,
        }
    }

    fn object(
        &mut self,
        mut tail: &'a str,
        mut read_value: impl FnMut(&mut Self, &'a str) -> Option<&'a str>,
    ) -> Option<&'a str> {
        if let Some(rest) = tail.strip_prefix('}') {
            return Some(rest);
        }
        // Indices survive reallocations and keep duplicate detection local
        // to this object, independent of its descendants' field counts.
        let mut keys = [0; MAX_KEYS];
        for count in 0..MAX_KEYS {
            let (key, rest) = string(tail)?;
            if keys[..count].iter().any(|&i| self.fields[i] == key) {
                return None;
            }
            keys[count] = self.fields.len();
            self.fields.push(key);
            let value = whitespace(rest).strip_prefix(':')?;
            tail = whitespace(read_value(self, value)?);
            if let Some(rest) = tail.strip_prefix('}') {
                return Some(rest);
            }
            tail = whitespace(tail.strip_prefix(',')?);
        }
        None
    }
}

/// The scan view drops nulls and booleans and converts numbers to text.
/// For dispatch, keep typed values separate from the ordered list of keys.
#[derive(Debug, PartialEq)]
pub(crate) struct ToolObject<'a> {
    pub keys: Vec<Cow<'a, str>>,
    pub values: Vec<Scalar<'a>>,
}

pub(crate) fn embedded(text: &str) -> bool {
    whitespace(text).trim_start().starts_with(['{', '[', '"'])
}

// A cost hint, never a validation shortcut. A wide character outside
// both samples takes the original Python path with every field checked.
pub(crate) fn wide_sample(text: &str) -> bool {
    const WINDOW: usize = 4096;
    let bytes = text.as_bytes();
    !bytes[..bytes.len().min(WINDOW)].is_ascii()
        || !bytes[bytes.len().saturating_sub(WINDOW)..].is_ascii()
}

impl ToolObject<'_> {
    // Only an owned value can contain decoded non-ASCII on the ASCII
    // input path. Plain borrowed spans don't need an extra linear scan.
    pub(crate) fn prefers_native_check(&self) -> bool {
        self.values.iter().any(|value| match value {
            Scalar::Text(Cow::Owned(s)) => wide_sample(s),
            Scalar::Object(child) => child.prefers_native_check(),
            _ => false,
        })
    }

    pub(crate) fn blocked(&self, policy: &streamredact::Policy) -> bool {
        let hit = |s: &str| policy.first_match(s.as_bytes()).is_some();
        self.keys.iter().zip(&self.values).any(|(key, value)| {
            hit(key)
                || match value {
                    Scalar::Text(s) => hit(s),
                    Scalar::Object(child) => child.blocked(policy),
                    _ => false,
                }
        })
    }
}

pub(crate) fn scalar_object(input: &str) -> Option<ToolObject<'_>> {
    let input = whitespace(input).strip_prefix('{')?;
    // Skip decoding an earlier large string if the final value already
    // requires Python. This is only a fallback hint. The full parser below
    // still validates every token and trailing JSON whitespace.
    let last = input.trim_end().strip_suffix('}')?.trim_end();
    if last.ends_with(']') {
        return None;
    }
    if last.as_bytes().last().is_some_and(u8::is_ascii_digit) {
        let n = last
            .bytes()
            .rev()
            .take(33)
            .take_while(u8::is_ascii_digit)
            .count();
        // Leave large integers on the fallback path without decoding
        // a preceding large string. A long fractional part may still fit.
        let before = &last[..last.len() - n];
        let prefix = before.strip_suffix(['+', '-']).unwrap_or(before);
        if n > 32 || (n > 18 && !prefix.ends_with(['.', 'e', 'E'])) {
            return None;
        }
    }
    let mut remaining = MAX_NODES;
    let (object, rest) = tool_object(input, 1, &mut remaining)?;
    whitespace(rest).is_empty().then_some(object)
}

// Give each object its own duplicate-key scope. Bound speculative work
// across the tree and let the strict Python loader handle larger shapes.
fn tool_object<'a>(
    input: &'a str,
    depth: usize,
    remaining: &mut usize,
) -> Option<(ToolObject<'a>, &'a str)> {
    if depth > 4 {
        return None;
    }
    let mut doc = Document {
        fields: Vec::new(),
        nodes: 0,
    };
    let mut values = Vec::new();
    let rest = doc.object(whitespace(input), |_, value| {
        *remaining = remaining.checked_sub(1)?;
        let value = whitespace(value);
        let (field, rest) = if let Some(body) = value.strip_prefix('{') {
            let (nested, rest) = tool_object(body, depth + 1, remaining)?;
            (Scalar::Object(Box::new(nested)), rest)
        } else {
            scalar(value)?
        };
        values.push(field);
        Some(rest)
    })?;
    Some((
        ToolObject {
            keys: doc.fields,
            values,
        },
        rest,
    ))
}

pub(crate) fn fields(input: &str) -> Option<Vec<Cow<'_, str>>> {
    let input = whitespace(input);
    if !input.starts_with('{') {
        return None;
    }
    result_fields(input)
}

pub(crate) fn result_fields(input: &str) -> Option<Vec<Cow<'_, str>>> {
    let input = whitespace(input);
    if !input.starts_with(['{', '[', '"']) {
        return None;
    }
    let mut doc = Document {
        fields: Vec::new(),
        nodes: 0,
    };
    let rest = doc.value(input, 0)?;
    whitespace(rest).is_empty().then_some(doc.fields)
}

#[cfg(test)]
mod tests {
    use super::{fields, result_fields};

    #[test]
    fn native_text_checks_use_decoded_keys_and_values_in_each_scope() {
        let policy = streamredact::Policy::compile(&[r"DEMO-[0-9]{6}"], &[]).unwrap();
        for (tail, denied) in [
            (r#"{"DEMO-12345\u0036":null}"#, true),
            (r#"{"value":"DEMO-12345\u0036"}"#, true),
            (r#"{"value":"DEMO-12345\u0058"}"#, false),
            (r#"{"a":"DEMO-123","b":"456"}"#, false),
        ] {
            let raw = format!(r#"{{"meta":{{"text":"\uD83D\uDE00"}},"object":{tail}}}"#);
            let object = super::scalar_object(&raw).unwrap();
            assert!(object.prefers_native_check());
            assert_eq!(object.blocked(&policy), denied);
        }
        assert!(super::embedded(" \t\u{2003}[\"x\"]"));
        assert!(super::embedded("\n  {"));
        assert!(super::embedded("\""));
        assert!(!super::embedded("x{"));
    }

    #[test]
    fn provisional_scan_requires_a_stable_decoded_hit() {
        let policy = streamredact::Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[]).unwrap();
        let tail = "x".repeat(65536);
        for pad in [0, 16363, 16372, 16373, 16374, 16380, 16384, 32740, 32768] {
            for suffix in ["X", " ", "한", "_"] {
                let body = format!(
                    r#"{{"key":"{} DEMO-12345\u0036{suffix}{tail}"}}"#,
                    "x".repeat(pad)
                );
                let fields = super::fields(&body).unwrap();
                let blocked = super::blocked_prefix(&policy, &body);
                let full = policy.first_match(fields[1].as_bytes()).is_some();
                assert!(!blocked || full, "false positive at {pad} {suffix}");
                if pad == 0 {
                    assert_eq!(blocked, full);
                }
            }
        }
        let dense = r#"DEMO-12345\u0036 "#.repeat(4096);
        assert!(super::blocked_prefix(
            &policy,
            &format!(r#"{{"key":"{dense}"}}"#)
        ));
        for body in [
            r#"{"k":"\ud800"#,
            r#"{"k":"\q"#,
            r#"{"k":"\u0z"#,
            r#"{"a":[1],"k":""#,
        ] {
            assert!(!super::blocked_prefix(&policy, &format!("{body}{dense}")));
        }
    }

    #[test]
    fn escape_runs_preserve_boundaries_and_validate_the_tail() {
        for (unit, decoded) in [
            (r"\n", "\n"),
            (r"\t", "\t"),
            (r"\b", "\x08"),
            (r"\r", "\r"),
            (r"\f", "\x0c"),
            (r"\/", "/"),
            (r"\\", "\\"),
            (r#"\""#, "\""),
            (r"\u0000", "\0"),
            (r"\u00E9", "é"),
            (r"\ud55C", "한"),
            (r"\uD83D\uDE00", "😀"),
        ] {
            let n = super::ESCAPE_BLOCK / unit.len();
            for count in [
                1,
                n - 1,
                n,
                n + 1,
                2 * n - 1,
                2 * n,
                2 * n + 1,
                4 * n - 1,
                4 * n,
                4 * n + 1,
                3000,
            ] {
                let text = unit.repeat(count);
                let body = format!(r#"{{"a":"前{text}\u0041끝"}}"#);
                let expected = format!("前{}A끝", decoded.repeat(count));
                assert_eq!(fields(&body).unwrap()[1], expected);
                assert_eq!(
                    super::scalar_object(&body).unwrap().values[0],
                    super::Scalar::Text(expected.into())
                );
                for invalid in [r"\q", r"\ud800", r"\uDC00", "\x1f", "\\한"] {
                    let bad = format!(r#"{{"a":"{text}{invalid}{text}"}}"#);
                    assert!(fields(&bad).is_none());
                    assert!(super::scalar_object(&bad).is_none());
                }
            }
        }
    }

    #[test]
    fn mixed_runs_validate_plain_bytes_and_resume_at_exact_boundaries() {
        for (escaped, expected) in [
            (r"\n", "\n"),
            (r"\u0058", "X"),
            (r"\uD83D\uDE00", "😀"),
            (r#"\""#, "\""),
        ] {
            for gap in [
                " ",
                "name=hello;",
                "한字🙂",
                &"s".repeat(94),
                &"k".repeat(140),
            ] {
                let unit = format!("{escaped}{gap}");
                let decoded = format!("{expected}{gap}");
                for count in [3, 17, 191, 513, 2048] {
                    let raw = unit.repeat(count);
                    let object = format!(r#"{{"x":"{raw}\u0041{raw}"}}"#);
                    let run = decoded.repeat(count);
                    assert_eq!(fields(&object).unwrap()[1], format!("{run}A{run}"));
                    for invalid in ["\x00", "\x1f", "\"", r"\uD800", r"\q"] {
                        let bad = format!(r#"{{"x":"{raw}{invalid}{raw}"}}"#);
                        assert!(fields(&bad).is_none());
                    }
                }
            }
        }
        for invalid in ["\x00", "\x1f", "\""] {
            let raw = format!(r"\nword{invalid}").repeat(1024);
            assert!(fields(&format!(r#"{{"x":"{raw}"}}"#)).is_none());
        }
    }

    #[test]
    fn every_mixed_stride_checks_the_first_different_record() {
        for gap in 1..=super::ESCAPE_BLOCK {
            let plain = "x".repeat(gap);
            let raw = format!(r"\u0041{plain}");
            let decoded = format!("A{plain}");
            let block = super::ESCAPE_BLOCK.div_ceil(raw.len());
            for n in [2 * block - 1, 2 * block, 2 * block + 1, 5 * block] {
                let prefix = raw.repeat(n);
                let suffix = raw.repeat(80);
                let text = format!(r#"{{"note":"{prefix}\u0042{plain}{suffix}"}}"#);
                assert_eq!(
                    fields(&text).unwrap()[1],
                    format!("{}B{plain}{}", decoded.repeat(n), decoded.repeat(80))
                );
                let bad = format!(r#"{{"note":"{prefix}\u0041{plain}\q{suffix}"}}"#);
                assert!(super::scalar_object(&bad).is_none());
            }
        }
    }

    #[test]
    fn padded_json_only_skips_json_whitespace() {
        for n in [0, 1, 31, 32, 33, 65535, 1048576] {
            for c in [" ", "\t", "\n", "\r"] {
                let pad = c.repeat(n);
                let text = format!("{pad}\n\t{{\"k\":\"한\"}}{pad}");
                assert_eq!(result_fields(&text).unwrap(), ["k", "한"]);
                for other in ["\u{00a0}", "\u{000c}", "\u{2003}"] {
                    assert!(result_fields(&format!("{pad}{other}{{}}")).is_none());
                }
            }
        }
    }

    #[test]
    fn dispatch_preserves_scalar_types_or_defers_the_whole_object() {
        use super::{Scalar::*, scalar_object};
        assert!(scalar_object(" { } \n").unwrap().keys.is_empty());
        let obj = scalar_object(r#"{"\u0061":"\ud83d\ude00","":"false","b":"\u0000","x":-0,"m":-123,"t":true,"f":false,"n":null}"#).unwrap();
        assert_eq!(obj.keys, ["a", "", "b", "x", "m", "t", "f", "n"]);
        assert_eq!(
            obj.values,
            [
                Text("😀".into()),
                Text("false".into()),
                Text("\0".into()),
                Int(0),
                Int(-123),
                Bool(true),
                Bool(false),
                Null
            ]
        );
        for value in [
            "-0.0",
            "1e9",
            "-1.2E+30",
            "5e-324",
            "0.123456789012345678901234567890",
        ] {
            let text = format!(r#"{{"k":{value}}}"#);
            assert_eq!(scalar_object(&text).unwrap().values, [Decimal(value)]);
        }
        let nested = scalar_object(r#"{"x":{"x":true},"y":{"x":1},"z":{}}"#).unwrap();
        let Object(first) = &nested.values[0] else {
            panic!("expected object")
        };
        assert_eq!(first.values, [Bool(true)]);
        for bad in [
            r#"{"x":{"a":1,"\u0061":2}}"#,
            r#"{"x":{"k":1},"x":2}"#,
            r#"{"x":{"x":{"x":{"x":{}}}}}"#,
            r#"{"x":{"k":true,}}"#,
        ] {
            assert!(scalar_object(bad).is_none());
        }
        for value in ["-0", " -12", "999999999999999999"] {
            let text = format!(r#"{{"k" :  {value} }}"#);
            assert_eq!(
                scalar_object(&text).unwrap().values,
                [Int(value.trim().parse().unwrap())]
            );
        }
        for value in [
            "-01",
            "1234567890123456789",
            "0.",
            "1.e2",
            "1e",
            "1e+",
            "-.4",
            "01.2",
            "1e-2.5",
            "0.1234567890123456789012345678901",
            "true0",
            "NaN",
            "nul",
            "[]",
            r#"["x","y"]"#,
        ] {
            let s = format!(r#"{{"a":{value},"b":"ok"}}"#);
            assert!(scalar_object(&s).is_none());
            let last = format!(r#"{{"a":"ok","b":{value}}}"#);
            assert!(scalar_object(&last).is_none());
        }
        for bad in [
            r#"{"a":"one","\u0061":"two"}"#,
            r#"{"x":"\ud800"}"#,
            r#"{"k":"bad\q"}"#,
            r#"{"a":"b",}"#,
            r#"[] "#,
            r#"{}{}"#,
            "{\"a\":\"\n\"}",
            "{}\u{a0}",
        ] {
            assert!(scalar_object(bad).is_none(), "{bad:?}");
        }
        for count in [16, 17] {
            let items: Vec<_> = (0..count).map(|n| format!(r#""{n}":"ok""#)).collect();
            let body = format!("{{{}}}", items.join(","));
            assert_eq!(scalar_object(&body).is_some(), count == 16);
        }
    }

    #[test]
    fn canonical_integer_fields_only() {
        assert_eq!(
            result_fields("[-0,0,-1,999999999999999999]").unwrap(),
            ["0", "0", "-1", "999999999999999999"]
        );
        for text in [
            "[-]",
            "[+1]",
            "[-01]",
            "[1e2]",
            "[1.0]",
            "[1234567890123456789]",
        ] {
            assert!(result_fields(text).is_none(), "{text}");
        }
    }

    #[test]
    fn nested_fields_preserve_order_scope_and_limits() {
        let data = r#"{"x":[{"x":"a"},null,false,{"x":"b"}],"y":{"a":["c",true]}}"#;
        assert_eq!(
            fields(data).unwrap(),
            ["x", "x", "a", "x", "b", "y", "a", "c"]
        );
        assert!(fields("[]").is_none());
        assert_eq!(
            result_fields(r#" ["a",{"b":"c"}] "#).unwrap(),
            ["a", "b", "c"]
        );
        assert_eq!(result_fields(r#""a\nb""#).unwrap(), ["a\nb"]);
        for data in [
            r#"{"x":[{"a":"x","\u0061":"y"}]}"#,
            r#"{"x":[],"\u0078":"y"}"#,
            r#"{"x":[false,]}"#,
            r#"[truefalse]"#,
            r#"{"x":[null] "y":[]}"#,
            r#"["a"]{}"#,
            r#"{"i":[01]}"#,
            r#"[{"x":"\uDE00"}]"#,
        ] {
            assert!(result_fields(data).is_none(), "{data}");
        }
        for depth in [32, 33] {
            let text = format!("{}null{}", "[".repeat(depth), "]".repeat(depth));
            assert_eq!(result_fields(&text).is_some(), depth == 32);
        }
        for count in [255, 256] {
            let text = format!("[{}]", vec!["false"; count].join(","));
            assert_eq!(result_fields(&text).is_some(), count == 255);
        }
    }

    #[test]
    fn short_ascii_runs_stop_at_json_and_utf8_boundaries() {
        for width in 0..=10 {
            let span = "x".repeat(width);
            let text = format!(r#""\n{span}한\t{span}\\\u0061""#);
            assert_eq!(
                result_fields(&text).unwrap(),
                [format!("\n{span}한\t{span}\\a")]
            );
            for byte in 0..=31 {
                let bad = format!("\"\\n{span}{}\"", char::from(byte));
                assert!(result_fields(&bad).is_none());
            }
        }
    }

    #[test]
    fn dense_short_escapes_keep_validation_and_key_identity() {
        let run = r#"\n\t\\\"\/"#.repeat(128);
        let object = format!(r#"{{"x":"{run}\ud83d\ude00"}}"#);
        let decoded = fields(&object).unwrap();
        assert_eq!(decoded[1], "\n\t\\\"/".repeat(128) + "😀");
        for tail in [r"\q", r"\uDC00", "\\한", "\x01", "\\"] {
            let bad = format!(r#"{{"x":"{run}{tail}"}}"#);
            assert!(fields(&bad).is_none());
        }
        let duplicate = format!(r#"{{"{run}a":"x","{run}\u0061":"y"}}"#);
        assert!(fields(&duplicate).is_none());
    }

    #[test]
    fn returns_ordered_decoded_fields_only_for_unambiguous_plain_objects() {
        assert_eq!(fields(" {} \t"), Some(vec![]));
        assert_eq!(
            fields(r#"{"":"", "text":"한글 😄,:{}", "x":"y"}"#),
            Some(
                vec!["", "", "text", "한글 😄,:{}", "x", "y"]
                    .into_iter()
                    .map(std::borrow::Cow::Borrowed)
                    .collect()
            )
        );
        let escaped = fields(r#"{"\u0078":"line\n\ud83d\ude00"}"#).unwrap();
        assert_eq!(escaped, ["x", "line\n😀"]);
        for invalid in [
            r#"{"x":"a","x":"b"}"#,
            r#"{"x":"\ud800"}"#,
            r#"{"x":"v","\u0078":"v"}"#,
            r#"{"x":[1.0]}"#,
            "{\"x\":\"\u{1f}\"}",
            r#"{"x":"v",}"#,
            r#"{}[]"#,
            "\u{a0}{}",
        ] {
            assert_eq!(fields(invalid), None, "{invalid:?}");
        }
    }
}
