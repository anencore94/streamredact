//! Recognize flat JSON string maps. Anything outside this subset goes through
//! the adapter's full JSON decoder, including duplicate keys or unpaired surrogates.
use crate::json_escape::{Escape, short_escape};
use memchr::memchr2;
use std::borrow::Cow;

fn whitespace(s: &str) -> &str {
    s.trim_start_matches([' ', '\t', '\n', '\r'])
}

fn string(input: &str) -> Option<(Cow<'_, str>, &str)> {
    let mut s = input.strip_prefix('"')?;
    let mut decoded: Option<String> = None;
    let mut unicode_escapes = 0;
    loop {
        let end = memchr2(b'"', b'\\', s.as_bytes())?;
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
        let buf = decoded.get_or_insert_with(|| {
            // Reserve through the next quote, not the entire remaining object.
            let tail = memchr::memchr(b'"', rest.as_bytes()).unwrap_or(rest.len());
            String::with_capacity(span.len() + tail)
        });
        buf.push_str(span);
        // Consume adjacent short escapes together without restarting the
        // delimiter search for every escaped byte.
        s = rest;
        while let [b'\\', byte, ..] = s.as_bytes() {
            if *byte == b'u' {
                break;
            }
            buf.push(short_escape(*byte)?);
            s = &s[2..];
        }
        if !s.starts_with('\\') {
            continue;
        }
        if unicode_escapes == 32 {
            return None;
        }
        unicode_escapes += 1;
        let rest = s;
        let mut escape = Escape::AfterSlash;
        let mut bytes = rest[1..].bytes();
        loop {
            if let Some(c) = escape.advance(bytes.next()?).ok()? {
                buf.push(c);
                break;
            }
        }
        s = &rest[rest.len() - bytes.len()..];
    }
}

pub(crate) fn fields(input: &str) -> Option<Vec<Cow<'_, str>>> {
    let mut tail = whitespace(whitespace(input).strip_prefix('{')?);
    let mut fields = Vec::new();
    if !tail.starts_with('}') {
        loop {
            // Bound linear duplicate checks and allocation on complex objects.
            if fields.len() == 32 {
                return None;
            }
            let (key, rest) = string(tail)?;
            if fields.iter().step_by(2).any(|seen| seen == &key) {
                return None;
            }
            let (value, rest) = string(whitespace(whitespace(rest).strip_prefix(':')?))?;
            fields.extend([key, value]);
            tail = whitespace(rest);
            match tail.strip_prefix(',') {
                Some(rest) => tail = whitespace(rest),
                None => break,
            }
        }
    }
    whitespace(tail.strip_prefix('}')?)
        .is_empty()
        .then_some(fields)
}

#[cfg(test)]
mod tests {
    use super::fields;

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
            r#"{"x":[]}"#,
            "{\"x\":\"\u{1f}\"}",
            r#"{"x":"v",}"#,
            r#"{}[]"#,
            "\u{a0}{}",
        ] {
            assert_eq!(fields(invalid), None, "{invalid:?}");
        }
    }
}
