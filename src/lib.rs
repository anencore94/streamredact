//! Delete or replace matching bytes as a stream arrives. Matches may cross reads.
//! Use [`Policy::redactor`] for deletion or [`Policy::replacer_shared`] for a visible marker.
//!
//! ## Replace an ID split across reads
//!
//! ```rust
#![doc = include_str!("../examples/quickstart.rs")]
//! ```
//!
//! ## Inspect before dispatch
//!
//! To send zero bytes on denial, hold the complete request until every field passes.
//! Inspect agent data for bounded regex matches, nearby keywords and protected code.
//! Use [`CodeIndex`] to detect excerpts from a local reference corpus as a
//! file-reading tool emits bytes. Keep the result local until the verdict.
//!
//! Compile a [`Policy`] once and create a fresh [`Scan`] for each logical field.
//! Split a single field into chunks at any byte offset. The scanner preserves
//! matches across chunk boundaries and reports offsets within the field.
//!
//! ```
//! use streamredact::{Hit, Policy};
//!
//! let policy = Policy::compile(
//!     &[r"\bDEMO-[0-9]{6}\b"],
//!     &[("account", "transfer", 12)],
//! )?;
//! let mut scan = policy.scan();
//! scan.push(b"demo-");
//! scan.push(b"123456");
//! assert_eq!(scan.finish(), Some(Hit { rule: 0, start: 0, end: 11 }));
//! # Ok::<(), streamredact::PolicyError>(())
//! ```
//!
//! Supply decoded field bytes when the input is wrapped in a format such as
//! JSON. Call [`Scan::finish`] before treating a field as clear. The caller
//! controls when inspected content is released.

#![warn(missing_docs)]

mod candidates;
mod checksum;
mod code;
pub mod hooks;
mod identifiers;
mod json_stream;
pub use json_stream::{JsonPlan, JsonReport};
pub mod presets;
mod redact;
mod renames;
pub use code::{CodeIndex, CodeScan};
pub use redact::{PendingOutput, Redactor, Replacer, StreamRedactor};
pub use renames::{RenameIndex, RenameScan};

use regex::bytes::{Regex, RegexBuilder};
use regex_automata::{Input, meta::Regex as MultiRegex, util::syntax};
use regex_syntax::{ParserBuilder, hir::Look};
use std::{error::Error, fmt, sync::Arc};
use unicode_normalization::UnicodeNormalization;

/// Make a comparison view of one complete, decoded field. Remove four common
/// invisible separators before NFKC composition, then whitespace and ASCII
/// hyphens. Use alongside an exact check. Never forward this value in place
/// of the original or use its byte offsets to edit the original text.
///
/// ```
/// assert_eq!(streamredact::normalize_for_match("송\u{200b}금 １２-３"), "송금123");
/// ```
pub fn normalize_for_match(text: &str) -> String {
    text.chars()
        .filter(|c| !matches!(c, '\u{200b}' | '\u{200c}' | '\u{200d}' | '\u{feff}'))
        .nfkc()
        // Include the additional ASCII separators recognized by Python isspace.
        .filter(|c| !c.is_whitespace() && !matches!(c, '-' | '\u{1c}'..='\u{1f}'))
        .collect()
}

const WINDOW: usize = 16 * 1024;
const MAX_MATCH: usize = 1024;
const MAX_RULES: usize = 128;
const MAX_PATTERN_BYTES: usize = 4096;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
/// The earliest hit, breaking ties by rule index.
pub struct Hit {
    /// Zero-based rule index (regex then proximity), or source index for [`CodeIndex`].
    pub rule: usize,
    /// Inclusive byte offset from the start of this field.
    pub start: usize,
    /// Exclusive byte offset from the start of this field.
    pub end: usize,
}

#[derive(Debug)]
/// Returned when a rule or its compilation cost is outside the supported limits.
pub struct PolicyError(&'static str);

impl fmt::Display for PolicyError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.0)
    }
}
impl Error for PolicyError {}

/// Compiled rules shared by one or more independent field scans.
pub struct Policy {
    matcher: Matcher,
    candidates: Option<Box<candidates::Filter>>,
    checked: Option<Box<checksum::Checked>>,
    overlap: usize,
    probe: Option<redact::Probe>,
    long_probe: Option<redact::Probe>,
    #[cfg(all(
        target_arch = "aarch64",
        target_feature = "neon",
        target_endian = "little"
    ))]
    block: Option<(usize, [u8; 16])>,
    fixed: Option<Box<redact::Fixed>>,
    columns: Option<Box<redact::Columns>>,
}

enum Matcher {
    Identifiers(identifiers::Identifiers),
    Multiple(Box<MultiRegex>, Vec<Regex>),
    Separate(Vec<Regex>),
}

impl Matcher {
    fn find(&self, bytes: &[u8], cursor: usize) -> Option<Hit> {
        match self {
            Matcher::Identifiers(ids) => ids.find(bytes, cursor),
            Matcher::Multiple(regex, _) => {
                let m = regex.find(Input::new(bytes).range(cursor..))?;
                Some(Hit {
                    rule: m.pattern().as_usize(),
                    start: m.start(),
                    end: m.end(),
                })
            }
            Matcher::Separate(rules) => rules
                .iter()
                .enumerate()
                .filter_map(|(rule, regex)| {
                    let m = regex.find_at(bytes, cursor)?;
                    Some(Hit {
                        rule,
                        start: m.start(),
                        end: m.end(),
                    })
                })
                .min_by_key(|hit| (hit.start, hit.rule)),
        }
    }
}

impl Policy {
    /// Compile regex and proximity rules in the supplied order.
    ///
    /// Regexes use byte syntax with ASCII case-insensitive matching by default.
    /// Matches must consume between 1 and 1,024 bytes. Only ASCII `\b` and
    /// `\B` assertions are supported. The policy accepts up to 128 rules.
    ///
    /// Each proximity rule has two ASCII words of 1 to 64 bytes, consisting of
    /// letters, digits or underscores. The rule matches whole words in either
    /// order, with up to the given number of intervening bytes. This includes
    /// whitespace, punctuation and newlines. At one start position the gap is
    /// greedy, consistent with bounded repetition in the regex rules.
    pub fn compile(
        patterns: &[&str],
        proximity: &[(&str, &str, usize)],
    ) -> Result<Self, PolicyError> {
        Self::build(patterns, proximity, true, &[])
    }

    /// Compile the original per-rule matcher for differential tests and benchmarks.
    pub fn compile_reference(
        patterns: &[&str],
        proximity: &[(&str, &str, usize)],
    ) -> Result<Self, PolicyError> {
        Self::build(patterns, proximity, false, &[])
    }

    /// Require a Luhn checksum for the selected zero-based regex indices.
    /// Each selected match must contain 13–19 ASCII digits with only spaces
    /// or hyphens as separators. Supply a pattern for the complete number.
    /// The regex chooses one candidate per start, using its usual greediness.
    /// A failed checksum never suppresses a different rule at the same offset.
    pub fn compile_with_luhn(
        patterns: &[&str],
        proximity: &[(&str, &str, usize)],
        indices: &[usize],
    ) -> Result<Self, PolicyError> {
        Self::build(patterns, proximity, true, indices)
    }

    fn build(
        patterns: &[&str],
        proximity: &[(&str, &str, usize)],
        combine: bool,
        indices: &[usize],
    ) -> Result<Self, PolicyError> {
        if patterns.len().saturating_add(proximity.len()) > MAX_RULES {
            return Err(PolicyError("too many rules"));
        }
        let mut mask = 0u128;
        for &index in indices {
            if index >= patterns.len() || mask & (1 << index) != 0 {
                return Err(PolicyError(
                    "expected distinct regex indices for Luhn validation",
                ));
            }
            mask |= 1 << index;
        }
        // Exact ID layouts need the usual syntax, width and probe analysis,
        // but never execute a per-rule regex. Avoid retaining those engines
        // during construction, especially for the 128-rule case.
        let ids = if combine
            && mask == 0
            && proximity.is_empty()
            && patterns.iter().all(|p| p.len() <= MAX_PATTERN_BYTES)
        {
            identifiers::Identifiers::compile(patterns)
        } else {
            None
        };
        let mut rules = Vec::new();
        let mut overlap = 1;
        let mut shortest = usize::MAX;
        let mut probe = None;
        let mut shapes = Vec::new();
        let mut sources = Vec::new();
        for pattern in patterns.iter().copied().map(|p| Ok(p.to_owned())).chain(
            proximity
                .iter()
                .map(|&(a, b, gap)| proximity_pattern(a, b, gap)),
        ) {
            let pattern = pattern?;
            if pattern.len() > MAX_PATTERN_BYTES {
                return Err(PolicyError("pattern source exceeds the byte limit"));
            }
            let hir = ParserBuilder::new()
                .utf8(false)
                .unicode(false)
                .case_insensitive(true)
                .build()
                .parse(&pattern)
                .map_err(|_| PolicyError("invalid byte regex"))?;
            let props = hir.properties();
            let width = props
                .maximum_len()
                .filter(|&n| n <= MAX_MATCH)
                .ok_or(PolicyError(
                    "regex must have a bounded match width of at most 1024 bytes",
                ))?;
            if props.minimum_len().is_none_or(|n| n == 0)
                || props
                    .look_set()
                    .iter()
                    .any(|look| !matches!(look, Look::WordAscii | Look::WordAsciiNegate))
            {
                return Err(PolicyError(
                    "empty matches and assertions other than ASCII word boundaries are unsupported",
                ));
            }
            if ids.is_none() {
                let rule = RegexBuilder::new(&pattern)
                    .unicode(false)
                    .case_insensitive(true)
                    .size_limit(256 * 1024)
                    .build()
                    .map_err(|_| PolicyError("regex compilation exceeded limits or failed"))?;
                rules.push(rule);
            }
            if combine {
                let next = redact::Probe::from_hir(&hir);
                if sources.is_empty() {
                    probe = next;
                } else {
                    probe = probe.and_then(|p| p.merge(next?));
                }
            }
            shortest = shortest.min(props.minimum_len().unwrap());
            overlap = overlap.max(width);
            if combine && mask == 0 && width <= redact::MAX_COLUMN_WIDTH {
                shapes.push(hir);
            }
            sources.push(pattern);
        }
        let fixed = if mask == 0 {
            redact::Fixed::compile(&sources, probe)
        } else {
            None
        };
        let columns = if fixed.is_none() && shortest == overlap && shapes.len() == sources.len() {
            redact::Columns::compile(&shapes, overlap)
        } else {
            None
        };
        if let Some(plan) = &columns {
            probe = Some(plan.probe);
        }
        let long_probe = columns.as_ref().and_then(|c| c.single).or(probe);
        #[cfg(all(
            target_arch = "aarch64",
            target_feature = "neon",
            target_endian = "little"
        ))]
        let block = probe.and_then(|p| p.block());
        let checked = (mask != 0).then(|| {
            Box::new(checksum::Checked {
                rules: rules.clone(),
                mask,
            })
        });
        if let Some(ids) = ids {
            return Ok(Self {
                matcher: Matcher::Identifiers(ids),
                candidates: None,
                checked,
                overlap,
                probe,
                long_probe,
                #[cfg(all(
                    target_arch = "aarch64",
                    target_feature = "neon",
                    target_endian = "little"
                ))]
                block,
                fixed,
                columns,
            });
        }
        let combined = if combine && rules.len() > 1 {
            MultiRegex::builder()
                .configure(MultiRegex::config().nfa_size_limit(Some(2 * 1024 * 1024)))
                .syntax(
                    syntax::Config::new()
                        .unicode(false)
                        .utf8(false)
                        .case_insensitive(true),
                )
                .build_many(&sources)
                .ok()
        } else {
            None
        };
        let matcher = match combined {
            Some(regex) => {
                // Every tied hit has the same end for fixed-width policies.
                // The checked matcher already retains its own rule list.
                let ties = if shortest == overlap || checked.is_some() || fixed.is_some() {
                    Vec::new()
                } else {
                    rules
                };
                Matcher::Multiple(Box::new(regex), ties)
            }
            None => Matcher::Separate(rules),
        };
        let candidates = if combine {
            candidates::Filter::compile(patterns, proximity, mask).map(Box::new)
        } else {
            None
        };
        Ok(Self {
            matcher,
            candidates,
            checked,
            overlap,
            probe,
            long_probe,
            #[cfg(all(
                target_arch = "aarch64",
                target_feature = "neon",
                target_endian = "little"
            ))]
            block,
            fixed,
            columns,
        })
    }

    /// Inspect a complete borrowed field with the same verdict and offsets
    /// as feeding it to a new scan and finishing. No window copy is needed.
    pub fn first_match(&self, data: &[u8]) -> Option<Hit> {
        let mut base = 0;
        let mut cursor = 0;
        while data.len() - base >= WINDOW {
            let safe = WINDOW - self.overlap;
            if let Some(hit) = self.inspect_window(&data[base..base + WINDOW], cursor, safe, base) {
                return Some(hit);
            }
            base += safe - 1;
            cursor = 1;
        }
        self.inspect_window(&data[base..], cursor, data.len() - base, base)
    }

    fn inspect_window(
        &self,
        bytes: &[u8],
        cursor: usize,
        before: usize,
        base: usize,
    ) -> Option<Hit> {
        if bytes.len() >= 256
            && self
                .candidates
                .as_ref()
                .is_some_and(|filter| !filter.possible(&bytes[cursor..]))
        {
            return None;
        }
        let hit = self.matcher.find(bytes, cursor)?;
        let hit = match &self.checked {
            Some(checked) => checked.verify(bytes, hit)?,
            None => hit,
        };
        (hit.start < before).then(|| Hit {
            rule: hit.rule,
            start: base + hit.start,
            end: base + hit.end,
        })
    }

    /// Start an inspection with zero-based offsets for a new field.
    pub fn scan(&self) -> Scan<'_> {
        Scan::new(ScanPolicy::Borrowed(self))
    }

    /// Start a field scan that keeps a shared policy alive until the scan ends.
    pub fn scan_shared(self: &Arc<Self>) -> Scan<'static> {
        Scan::new(ScanPolicy::Shared(Arc::clone(self)))
    }

    /// Keep a bounded suffix for one trusted, ordered sequence of text fields.
    pub fn turn_scan(self: &Arc<Self>) -> TurnScan {
        TurnScan {
            policy: Arc::clone(self),
            suffix: Vec::with_capacity(self.overlap + 1),
        }
    }
}

/// A local sequence of accepted fields. Treat the retained suffix as sensitive.
/// Use an independent scanner per tenant and session. Drop it when the session ends.
pub struct TurnScan {
    policy: Arc<Policy>,
    suffix: Vec<u8>,
}

impl TurnScan {
    /// Check the field alone and appended without separators to accepted history.
    /// Return true on denial. Only a clean field advances the suffix.
    pub fn inspect(&mut self, field: &[u8]) -> bool {
        let mut single = self.policy.scan();
        single.push(field);
        if single.finish().is_some() {
            return true;
        }
        let limit = self.policy.overlap + 1;
        if !self.suffix.is_empty() {
            let mut joined = self.policy.scan();
            joined.push(&self.suffix);
            // A full suffix starts with one context byte for ASCII boundaries.
            // Starting a search there could invent a word break after truncation.
            joined.cursor = usize::from(self.suffix.len() == limit);
            // Starts beyond the first new byte were already checked in isolation.
            // One extra byte settles the right boundary of the widest match.
            joined.push(&field[..field.len().min(limit)]);
            if joined.inspect(self.suffix.len() + 1).is_some() {
                return true;
            }
        }
        let tail = &field[field.len().saturating_sub(limit)..];
        self.suffix
            .drain(..(self.suffix.len() + tail.len()).saturating_sub(limit));
        self.suffix.extend_from_slice(tail);
        false
    }

    /// The retained payload is limited to maximum rule width plus one context byte.
    pub fn retained_bytes(&self) -> usize {
        self.suffix.len()
    }
}

fn proximity_pattern(a: &str, b: &str, gap: usize) -> Result<String, PolicyError> {
    let word = |s: &str| {
        !s.is_empty() && s.len() <= 64 && s.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
    };
    if !word(a) || !word(b) || gap > MAX_MATCH - a.len() - b.len() {
        return Err(PolicyError(
            "expected ASCII keywords of 1–64 bytes and a bounded gap",
        ));
    }
    Ok(format!(
        r"\b(?:{a}\b(?s:.){{0,{gap}}}\b{b}|{b}\b(?s:.){{0,{gap}}}\b{a})\b"
    ))
}

/// The state of a single scan, including a bounded window of input bytes.
pub struct Scan<'a> {
    policy: ScanPolicy<'a>,
    window: Vec<u8>,
    base: usize,
    cursor: usize,
    hit: Option<Hit>,
}

enum ScanPolicy<'a> {
    Borrowed(&'a Policy),
    Shared(Arc<Policy>),
}

impl AsRef<Policy> for ScanPolicy<'_> {
    fn as_ref(&self) -> &Policy {
        match self {
            Self::Borrowed(policy) => policy,
            Self::Shared(policy) => policy,
        }
    }
}

impl<'a> Scan<'a> {
    fn new(policy: ScanPolicy<'a>) -> Self {
        Self {
            policy,
            window: Vec::new(),
            base: 0,
            cursor: 0,
            hit: None,
        }
    }

    /// Append bytes from the same field and return a final hit if one is known.
    ///
    /// `None` is provisional until [`Self::finish`]. A match near the end of
    /// the window needs enough following bytes to settle its end offset and
    /// any trailing word boundary. Once a hit is known, subsequent calls return
    /// it without reading the supplied bytes.
    pub fn push(&mut self, mut bytes: &[u8]) -> Option<Hit> {
        while !bytes.is_empty() && self.hit.is_none() {
            // A complete window inside this read needs no staging. Keep one
            // byte of left context and the provisional suffix for the next
            // window. Only the unfinished tail must outlive this call.
            if bytes.len() >= WINDOW && self.window.is_empty() {
                let policy = self.policy.as_ref();
                let safe = WINDOW - policy.overlap;
                self.hit = policy.inspect_window(&bytes[..WINDOW], self.cursor, safe, self.base);
                self.base += safe - 1;
                self.cursor = 1;
                bytes = &bytes[safe - 1..];
                continue;
            }
            let take = bytes.len().min(WINDOW - self.window.len());
            if self.window.capacity() > WINDOW / 2
                && self.window.len() + take > self.window.capacity()
            {
                // The Vec growth strategy could otherwise nearly double the window allocation.
                self.window.reserve_exact(WINDOW - self.window.len());
            }
            self.window.extend_from_slice(&bytes[..take]);
            if self.window.len() == WINDOW {
                let safe = WINDOW - self.policy.as_ref().overlap;
                self.hit = self.inspect(safe);
                let discard = safe - 1;
                self.base += discard;
                self.cursor = 1;
                let keep = WINDOW - discard;
                // Reuse the caller's suffix only if this read supplied all
                // of it and another full window is available.
                if take >= keep && bytes.len() - take >= discard {
                    self.window.clear();
                    bytes = &bytes[take - keep..];
                    continue;
                }
                self.window.drain(..discard);
            }
            bytes = &bytes[take..];
        }
        self.hit
    }

    /// End the field and return its earliest hit, if any.
    pub fn finish(self) -> Option<Hit> {
        self.hit.or_else(|| self.inspect(self.window.len()))
    }

    fn inspect(&self, before: usize) -> Option<Hit> {
        self.policy
            .as_ref()
            .inspect_window(&self.window, self.cursor, before, self.base)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn full_reads_only_stage_the_unsettled_tail() {
        let policy = Policy::compile(&[r"\bLAB-[0-9]{6}\b"], &[]).unwrap();
        let mut input = vec![b' '; WINDOW * 64];
        let mut scan = policy.scan();
        assert_eq!(scan.push(&input), None);
        assert_eq!(scan.base + scan.window.len(), input.len());
        assert!(scan.window.capacity() < WINDOW);
        assert_eq!(scan.finish(), None);

        input[..10].copy_from_slice(b"LAB-123456");
        let mut scan = policy.scan();
        let hit = policy.first_match(&input).unwrap();
        assert_eq!(scan.push(&input), Some(hit));
        assert_eq!(scan.window.capacity(), 0);
        assert_eq!(scan.push(b"ignored"), Some(hit));
        assert_eq!(scan.finish(), Some(hit));
    }

    #[test]
    fn stitched_reads_match_staged_push_decisions_and_offsets() {
        let policy = Policy::compile(&[r"\bID[0-9]{3,6}\b", r"ABC.{0,32}DEF"], &[]).unwrap();
        let step = WINDOW - policy.overlap - 1;
        for prefix in [0, 1, step - 1, step, step + 1, WINDOW - 1] {
            for cut in [step, step * 2, step * 3] {
                for delta in [-8, -1, 0, 1, 8] {
                    let start = cut.checked_add_signed(delta).unwrap();
                    let mut data = vec![b'.'; WINDOW * 5 + 101];
                    data[start..start + 10].copy_from_slice(b" ID123456 ");
                    let mut direct = policy.scan();
                    let mut staged = policy.scan();
                    for chunk in [
                        &data[..prefix],
                        &data[prefix..WINDOW * 4],
                        &data[WINDOW * 4..],
                    ] {
                        let got = direct.push(chunk);
                        for part in chunk.chunks(1024) {
                            staged.push(part);
                        }
                        assert_eq!(got, staged.hit);
                    }
                    let expected = policy.first_match(&data);
                    assert_eq!(staged.finish(), expected);
                    assert_eq!(direct.finish(), expected);
                }
            }
        }
    }

    #[test]
    fn staging_does_not_grow_past_the_window_for_uneven_chunks() {
        let policy = Policy::compile(&["pattern"], &[]).unwrap();
        let mut scan = policy.scan();
        assert_eq!(scan.push(&vec![b'x'; WINDOW - 1]), None);
        assert_eq!(scan.push(b"x"), None);
        assert!(scan.window.capacity() <= WINDOW);
    }
}
