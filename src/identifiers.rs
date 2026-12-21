//! Exact specialization for a family of ASCII IDs with the same field layout.
use crate::Hit;
use crate::redact::screen::{Column, Screen};
use std::collections::HashMap;

enum Names {
    One(Vec<u8>),
    Many(HashMap<Vec<u8>, usize>),
}

pub(crate) struct Identifiers {
    names: Names,
    width: usize,
    delimiter: u8,
    digits: usize,
    left_boundary: bool,
    right_boundary: bool,
}

fn word(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || byte == b'_'
}

impl Identifiers {
    // Accept a deliberately narrow grammar. Every other expression keeps
    // the general regex engine, including embedded flags and mixed layouts.
    pub(crate) fn compile(sources: &[String]) -> Option<Self> {
        let mut layout = None;
        let mut names = HashMap::new();
        for (rule, pattern) in sources.iter().enumerate() {
            // Only remove the assertions explicitly present. Mixed boundary
            // requirements must retain rule-specific priority in the regex engine.
            let left = pattern.starts_with(r"\b");
            let right = pattern.ends_with(r"\b");
            let pattern = pattern.strip_prefix(r"\b").unwrap_or(pattern);
            let pattern = pattern.strip_suffix(r"\b").unwrap_or(pattern);
            let (prefix, count) = pattern.strip_suffix('}')?.split_once("[0-9]{")?;
            let (delimiter, name) = prefix.as_bytes().split_last()?;
            if !(1..=64).contains(&name.len())
                || !name.iter().copied().all(word)
                || !b"-_:/#".contains(delimiter)
                || !count.bytes().all(|b| b.is_ascii_digit())
            {
                return None;
            }
            let digits = count.parse::<usize>().ok()?;
            let shape = (name.len(), *delimiter, digits, left, right);
            if !(1..=64).contains(&digits) || layout.is_some_and(|l| l != shape) {
                return None;
            }
            layout = Some(shape);
            names.entry(name.to_ascii_lowercase()).or_insert(rule);
        }
        let (width, delimiter, digits, left_boundary, right_boundary) = layout?;
        // Duplicate names share the first rule, so a single distinct
        // prefix always resolves to rule zero.
        let names = if names.len() == 1 {
            Names::One(names.into_keys().next()?)
        } else {
            Names::Many(names)
        };
        Some(Self {
            names,
            width,
            delimiter,
            digits,
            left_boundary,
            right_boundary,
        })
    }

    pub(crate) fn find(&self, bytes: &[u8], cursor: usize) -> Option<Hit> {
        let offset = cursor + self.width;
        let limit = bytes.len().checked_sub(self.width + self.digits)?;
        if cursor >= limit {
            return None;
        }
        for (index, pos) in
            memchr::memchr_iter(self.delimiter, &bytes[offset..limit + self.width]).enumerate()
        {
            let start = cursor + pos;
            if let Some(hit) = self.verify(bytes, start) {
                return Some(hit);
            }
            // Switch only after repeated nearby misses. For sparse inputs
            // memchr alone can skip most of a window. The high nibble of
            // every ASCII digit is 3. Verify the remaining candidates in
            // order, including punctuation in the same nibble.
            if index == 7 && pos < 256 && limit - start > 256 {
                let screen = Screen(
                    Column::new(self.width, self.delimiter, 255),
                    Column::new(self.width + self.digits, b'0', 0xf0),
                );
                return screen
                    .scan(bytes, start + 1, limit, |i| match self.verify(bytes, i) {
                        Some(hit) => Err(hit),
                        None => Ok(()),
                    })
                    .err();
            }
        }
        None
    }

    #[inline]
    fn verify(&self, bytes: &[u8], start: usize) -> Option<Hit> {
        let split = start + self.width;
        let end = split + 1 + self.digits;
        if !bytes[end - 1].is_ascii_digit()
            || (self.right_boundary && bytes.get(end).is_some_and(|&b| word(b)))
            || (self.left_boundary && start > 0 && word(bytes[start - 1]))
            || !bytes[split + 1..end - 1].iter().all(u8::is_ascii_digit)
        {
            return None;
        }
        let prefix = &bytes[start..split];
        let rule = match &self.names {
            Names::One(name) => {
                if !prefix.eq_ignore_ascii_case(name) {
                    return None;
                }
                0
            }
            Names::Many(names) => {
                let mut name = [0; 64];
                name[..self.width].copy_from_slice(prefix);
                name[..self.width].make_ascii_lowercase();
                *names.get(&name[..self.width])?
            }
        };
        Some(Hit { rule, start, end })
    }
}
