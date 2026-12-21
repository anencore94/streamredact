//! Parameterized token windows for consistently renamed identifiers.
use crate::{Hit, PolicyError};
use std::{
    collections::{HashMap, VecDeque},
    sync::Arc,
};

const WORD: usize = 128;
const NAME: u32 = 256;
const LITERAL: u32 = 512;
const UNKNOWN: u32 = u32::MAX;

fn word(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

// Prove an oversized identifier prefix in whole blocks. Reduce all lanes
// without a per-byte exit so LLVM can vectorize the ASCII classification.
// A block containing any delimiter stays with the ordinary lexer.
fn word_prefix(bytes: &[u8]) -> usize {
    let mut n = 0;
    for block in bytes.chunks_exact(64) {
        if block.iter().fold(0u8, |bad, &b| bad | u8::from(!word(b))) != 0 {
            break;
        }
        n += 64;
    }
    n
}

fn symbol(bytes: &[u8], lookup: impl FnOnce(&[u8]) -> u32) -> u32 {
    if !word(bytes[0]) {
        u32::from(bytes[0])
    } else if bytes.len() > WORD {
        UNKNOWN
    } else if bytes[0].is_ascii_digit()
        || matches!(
            bytes,
            b"def"
                | b"fn"
                | b"func"
                | b"function"
                | b"return"
                | b"let"
                | b"const"
                | b"var"
                | b"if"
                | b"else"
                | b"for"
                | b"while"
                | b"in"
                | b"break"
                | b"continue"
                | b"class"
                | b"import"
                | b"from"
                | b"as"
                | b"match"
                | b"case"
                | b"true"
                | b"false"
                | b"null"
                | b"None"
                | b"True"
                | b"False"
                | b"async"
                | b"await"
                | b"try"
                | b"except"
                | b"raise"
        )
    {
        lookup(bytes)
    } else {
        NAME
    }
}

#[derive(Default)]
struct Lexer {
    pending: Vec<u8>,
    start: usize,
    offset: usize,
}

impl Lexer {
    fn feed(
        &mut self,
        bytes: &[u8],
        finish: bool,
        mut emit: impl FnMut(&[u8], usize, usize) -> bool,
    ) {
        for &byte in bytes {
            if word(byte) {
                if self.pending.is_empty() {
                    self.start = self.offset;
                }
                // One overflow byte makes this whole run unmatchable, even across chunks.
                if self.pending.len() <= WORD {
                    self.pending.push(byte);
                }
            } else {
                if !self.pending.is_empty() {
                    if emit(&self.pending, self.start, self.offset) {
                        return;
                    }
                    self.pending.clear();
                }
                if !matches!(byte, b' ' | b'\t'..=b'\r')
                    && emit(&[byte], self.offset, self.offset + 1)
                {
                    return;
                }
            }
            self.offset += 1;
        }
        if finish && !self.pending.is_empty() {
            emit(&self.pending, self.start, self.offset);
        }
    }
}

struct Token {
    start: usize,
    symbol: u32,
    name: [u8; WORD],
    len: usize,
}

struct Window {
    width: usize,
    tokens: VecDeque<Token>,
    key: Vec<u32>,
}

impl Window {
    fn new(width: usize) -> Self {
        Self {
            width,
            tokens: VecDeque::with_capacity(width),
            key: Vec::with_capacity(width),
        }
    }

    fn insert(&mut self, bytes: &[u8], start: usize, mut value: u32) -> bool {
        if self.tokens.len() == self.width {
            self.tokens.pop_front();
        }
        let mut name = [0; WORD];
        let mut len = 0;
        if value == NAME {
            len = bytes.len();
            name[..len].copy_from_slice(bytes);
            if let Some(i) = self
                .tokens
                .iter()
                .rev()
                .position(|t| &t.name[..t.len] == bytes)
            {
                value += 1 + i as u32;
            }
        }
        self.tokens.push_back(Token {
            start,
            symbol: value,
            name,
            len,
        });
        if self.tokens.len() < self.width {
            return false;
        }
        self.key.clear();
        let mut repeated = false;
        for (i, t) in self.tokens.iter().enumerate() {
            // Distance to the previous use encodes name equality. A predecessor
            // outside this window counts as a first occurrence.
            let mut value = t.symbol;
            if (NAME + 1..LITERAL).contains(&value) {
                if value - NAME > i as u32 {
                    value = NAME;
                } else {
                    repeated = true;
                }
            }
            self.key.push(value);
        }
        repeated
    }
}

/// Optional source index that matches consistent, one-to-one ASCII identifier
/// renames within a token window. Comments and strings are ordinary bytes.
/// Use alongside the exact index. A window must repeat at least one name.
pub struct RenameIndex {
    width: usize,
    literals: HashMap<Box<[u8]>, u32>,
    keys: HashMap<Box<[u32]>, usize>,
    punctuation: [bool; 256],
    required: Vec<memchr::memmem::Finder<'static>>,
}

impl RenameIndex {
    /// Compile 12–128 token windows from at most 1 MiB of references.
    /// Each source needs a usable window. Maximum 2,097,152 indexed symbols.
    pub fn compile(sources: &[&[u8]], width: usize) -> Result<Self, PolicyError> {
        if !(12..=128).contains(&width) || sources.is_empty() {
            return Err(PolicyError(
                "expected sources and 12–128 tokens per rename window",
            ));
        }
        let mut bytes_left = 1024 * 1024usize;
        let mut keys = HashMap::new();
        let mut literals = HashMap::new();
        let mut punctuation = [false; 256];
        for (source, bytes) in sources.iter().enumerate() {
            bytes_left = bytes_left
                .checked_sub(bytes.len())
                .ok_or(PolicyError("rename sources exceed 1 MiB"))?;
            let mut window = Window::new(width);
            let mut usable = false;
            let mut error = None;
            Lexer::default().feed(bytes, true, |word, start, _| {
                let value = symbol(word, |word| {
                    let next = literals.len() as u32 + LITERAL;
                    *literals.entry(Box::<[u8]>::from(word)).or_insert(next)
                });
                if value < NAME {
                    punctuation[value as usize] = true;
                }
                if value == UNKNOWN {
                    error = Some(PolicyError("reference word exceeds 128 bytes"));
                    return true;
                }
                if window.insert(word, start, value) {
                    usable = true;
                    keys.entry(window.key.clone().into_boxed_slice())
                        .or_insert(source);
                    if keys.len() * width > 2 * 1024 * 1024 {
                        error = Some(PolicyError("rename index exceeds the symbol budget"));
                        return true;
                    }
                }
                false
            });
            if let Some(e) = error {
                return Err(e);
            }
            if !usable {
                return Err(PolicyError(
                    "each source needs a full window with a repeated name",
                ));
            }
        }
        // Each distinct key describes a complete eligible window. Only
        // fixed tokens can be used as anchors, never a renameable identifier.
        let mut shared = keys.keys().next().unwrap().to_vec();
        shared.retain(|&s| !(NAME..LITERAL).contains(&s));
        for key in keys.keys() {
            if shared.is_empty() {
                break;
            }
            shared.retain(|s| key.contains(s));
        }
        let mut needles: Vec<_> = literals
            .iter()
            .filter(|(_, id)| shared.contains(id))
            .map(|(text, _)| text.to_vec())
            .chain(
                shared
                    .iter()
                    .copied()
                    .filter(|&s| s < NAME)
                    .map(|s| vec![s as u8]),
            )
            .collect();
        needles.sort_unstable_by(|a, b| b.len().cmp(&a.len()).then_with(|| a.cmp(b)));
        needles.dedup();
        let required = needles
            .into_iter()
            .take(4)
            .map(|bytes| memchr::memmem::Finder::new(&bytes).into_owned())
            .collect();
        Ok(Self {
            required,
            width,
            keys,
            literals,
            punctuation,
        })
    }

    /// Start a field. The scan holds one token window and a partial word.
    pub fn scan(self: &Arc<Self>) -> RenameScan {
        RenameScan {
            index: Arc::clone(self),
            lexer: Lexer::default(),
            window: Window::new(self.width),
            hit: None,
        }
    }
}

/// A single streaming field for a shared rename index.
pub struct RenameScan {
    index: Arc<RenameIndex>,
    lexer: Lexer,
    window: Window,
    hit: Option<Hit>,
}

impl RenameScan {
    fn feed(&mut self, bytes: &[u8], finish: bool) -> Option<Hit> {
        if self.hit.is_none() {
            self.lexer.feed(bytes, finish, |word, start, end| {
                let value = symbol(word, |word| {
                    *self.index.literals.get(word).unwrap_or(&UNKNOWN)
                });
                // No indexed window can cross an unseen number, reserved
                // word, punctuation byte or oversized word. Forget the prefix.
                if value == UNKNOWN || (value < NAME && !self.index.punctuation[value as usize]) {
                    self.window.tokens.clear();
                    return false;
                }
                if self.window.insert(word, start, value) {
                    if let Some(&rule) = self.index.keys.get(self.window.key.as_slice()) {
                        self.hit = Some(Hit {
                            rule,
                            start: self.window.tokens[0].start,
                            end,
                        });
                        return true;
                    }
                }
                false
            });
        }
        self.hit
    }

    /// Append bytes and report a final match if available.
    pub fn push(&mut self, bytes: &[u8]) -> Option<Hit> {
        if self.hit.is_some() {
            return self.hit;
        }
        // No reference can contain a word longer than WORD. Keep the
        // overflow sentinel across calls and never skip its delimiter.
        let mut bytes = bytes;
        if bytes.len() >= 512 {
            let prefix = word_prefix(bytes);
            if prefix > WORD {
                if self.lexer.pending.len() <= WORD {
                    self.feed(&bytes[..WORD + 1], false);
                    self.lexer.offset += prefix - (WORD + 1);
                } else {
                    self.lexer.offset += prefix;
                }
                bytes = &bytes[prefix..];
            }
        }
        let width = self.index.width;
        if bytes.len() >= (width * 16).max(512)
            && self.index.required.iter().any(|f| f.find(bytes).is_none())
        {
            // A non-word byte following a word settles that token. Standalone
            // punctuation also settles a token. Keep a full window of settled
            // tokens on each side, including any word split across pushes.
            let marker = |pair: &[u8]| {
                !word(pair[1]) && (word(pair[0]) || !matches!(pair[1], b' ' | b'\t'..=b'\r'))
            };
            let edge = bytes.len() / 3;
            let head = if self.lexer.pending.is_empty() && self.window.tokens.is_empty() {
                Some(0)
            } else {
                bytes[..edge]
                    .windows(2)
                    .enumerate()
                    .filter_map(|(i, p)| marker(p).then_some(i + 2))
                    .nth(width - 1)
            };
            let tail = bytes[bytes.len() - edge..]
                .windows(2)
                .enumerate()
                .rev()
                .filter_map(|(i, p)| marker(p).then_some(bytes.len() - edge + i + 2))
                .nth(width);
            if let (Some(head), Some(tail)) = (head, tail) {
                if head > 0 && self.feed(&bytes[..head], false).is_some() {
                    return self.hit;
                }
                self.window.tokens.clear();
                self.lexer.pending.clear();
                self.lexer.offset += tail - head;
                return self.feed(&bytes[tail..], false);
            }
        }
        self.feed(bytes, false)
    }

    /// Settle a trailing identifier or numeric token and return the first match.
    pub fn finish(mut self) -> Option<Hit> {
        self.feed(&[], true)
    }
}
