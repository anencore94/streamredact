//! Recognize flat JSON string maps. Anything outside this subset goes through
//! the adapter's full JSON decoder, including duplicate keys or unpaired surrogates.
use crate::json_escape::Escape;
use memchr::memchr2;
use std::borrow::Cow;

fn whitespace(s: &str) -> &str {
    s.trim_start_matches([' ', '\t', '\n', '\r'])
}

fn string(input: &str) -> Option<(Cow<'_, str>, &str)> {
    let mut s = input.strip_prefix('"')?;
    let mut decoded: Option<String> = None;
    let mut escapes = 0;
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
        // Let the reference decoder handle escape-dense strings in one pass.
        // Avoid copying a long prefix only to abandon it on an escape-heavy
        // tail. Extra backslashes may be literal or in later fields. In either
        // case the reference decoder preserves the same semantics.
        if escapes == 0
            && span.len() >= 65536
            && memchr::memchr_iter(b'\\', rest.as_bytes())
                .nth(32)
                .is_some()
        {
            return None;
        }
        if escapes == 32 {
            return None;
        }
        escapes += 1;
        let buf = decoded.get_or_insert_with(String::new);
        buf.push_str(span);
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
