//! Borrow ordered fields from bounded JSON tool payloads. Anything outside this subset goes through
//! the adapter's full JSON decoder, including duplicate keys or unpaired surrogates.
use crate::json_escape::{short_escape, unicode_escape};
use memchr::memchr2;
use std::borrow::Cow;

fn whitespace(s: &str) -> &str {
    s.trim_start_matches([' ', '\t', '\n', '\r'])
}

fn string(input: &str) -> Option<(Cow<'_, str>, &str)> {
    let mut s = input.strip_prefix('"')?;
    let mut decoded: Option<String> = None;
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
        // Consume adjacent escapes without restarting the delimiter search.
        s = rest;
        while let Some(code) = s.strip_prefix('\\') {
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
            b'{' => self.object(whitespace(&s[1..]), depth),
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

    fn object(&mut self, mut tail: &'a str, depth: usize) -> Option<&'a str> {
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
            tail = whitespace(self.value(value, depth + 1)?);
            if let Some(rest) = tail.strip_prefix('}') {
                return Some(rest);
            }
            tail = whitespace(tail.strip_prefix(',')?);
        }
        None
    }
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
