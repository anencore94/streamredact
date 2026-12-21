//! Remove matched bytes as soon as the policy can settle their positions.
mod columns;
pub(crate) use columns::{Columns, MAX_WIDTH as MAX_COLUMN_WIDTH};
mod fixed;
#[cfg(all(
    target_arch = "aarch64",
    target_feature = "neon",
    target_endian = "little"
))]
mod lane;
pub(crate) mod screen;
#[cfg(all(
    target_arch = "aarch64",
    target_feature = "neon",
    target_endian = "little"
))]
mod short;
use super::{Matcher, Policy, checksum};
pub(crate) use fixed::Fixed;
use std::io::{self, BufRead, Write};

// If all patterns require one of a few bytes at the same offset, their
// absence rules out all starts up through that position. Inspect parsed
// literals only, never the syntax of escapes, flags or alternatives.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) struct Probe {
    offset: usize,
    bytes: [u8; 4],
    len: u8,
}

impl Probe {
    #[cfg(all(target_arch = "aarch64", target_feature = "neon"))]
    #[inline(always)]
    fn quick_absent(self, data: &[u8]) -> bool {
        use std::arch::aarch64::*;
        let [a, b, ..] = self.bytes;
        if (256..=JOIN).contains(&data.len()) {
            return self.len == 1 && data[0] != a && !screen::contains(a, data);
        }
        if data.len() == 1 {
            let x = data[0];
            return x != a
                && (self.len < 2 || x != b)
                && (self.len < 3 || (x != self.bytes[2] && x != self.bytes[3]));
        }
        let [_, _, c, d] = self.bytes;
        // SAFETY: Each load is bounded by the length check. Use the
        // first and last vector for reads that aren't a multiple of 16.
        unsafe {
            if (16..=32).contains(&data.len()) {
                let x = vld1q_u8(data.as_ptr());
                let y = vld1q_u8(data.as_ptr().add(data.len() - 16));
                let test = |v| vorrq_u8(vceqq_u8(x, vdupq_n_u8(v)), vceqq_u8(y, vdupq_n_u8(v)));
                let mut m = test(a);
                if self.len >= 2 {
                    m = vorrq_u8(m, test(b));
                }
                if self.len > 2 {
                    m = vorrq_u8(m, vorrq_u8(test(c), test(d)));
                }
                return vmaxvq_u8(m) == 0;
            }
            if data.len() == 8 {
                let x = vld1_u8(data.as_ptr());
                let mut m = vceq_u8(x, vdup_n_u8(a));
                if self.len >= 2 {
                    m = vorr_u8(m, vceq_u8(x, vdup_n_u8(b)));
                }
                if self.len > 2 {
                    m = vorr_u8(
                        m,
                        vorr_u8(vceq_u8(x, vdup_n_u8(c)), vceq_u8(x, vdup_n_u8(d))),
                    );
                }
                return vmaxv_u8(m) == 0;
            }
        }
        false
    }

    // Fixed plans keep the same probe across read sizes. Only reuse
    // their lookup table when each trigger has a distinct low nibble.
    #[inline(always)]
    fn absent_large(&self, _policy: &Policy, data: &[u8]) -> bool {
        #[cfg(all(
            target_arch = "aarch64",
            target_feature = "neon",
            target_endian = "little"
        ))]
        if self.len == 1 {
            return !screen::contains(self.bytes[0], data);
        } else if self.len > 2 {
            if let Some(table) = _policy.fixed.as_ref().and_then(|f| f.table.as_ref()) {
                return screen::table_absent(table, *self, data);
            }
        }
        self.absent(data)
    }

    pub(crate) fn merge(mut self, next: Self) -> Option<Self> {
        if self.offset != next.offset {
            return None;
        }
        let byte = next.bytes[0];
        let len = self.len as usize;
        if !self.bytes[..len].contains(&byte) {
            *self.bytes.get_mut(len)? = byte;
            self.len += 1;
        }
        Some(self)
    }

    #[inline]
    fn absent(&self, data: &[u8]) -> bool {
        let [a, b, c, d] = self.bytes;
        match self.len {
            #[cfg(all(target_arch = "aarch64", target_feature = "neon"))]
            1 if data.len() >= 256 => !screen::contains(a, data),
            1 => memchr::memchr(a, data).is_none(),
            2 => memchr::memchr2(a, b, data).is_none(),
            3 => memchr::memchr3(a, b, c, data).is_none(),
            _ => memchr::memchr2(a, b, data).is_none() && memchr::memchr2(c, d, data).is_none(),
        }
    }

    pub(crate) fn from_hir(hir: &regex_syntax::hir::Hir) -> Option<Self> {
        use regex_syntax::hir::HirKind;
        let parts = match hir.kind() {
            HirKind::Concat(parts) => parts.as_slice(),
            _ => std::slice::from_ref(hir),
        };
        let mut offset = 0;
        let mut fallback = None;
        for part in parts {
            if let HirKind::Literal(lit) = part.kind() {
                for (i, &byte) in lit.0.iter().enumerate() {
                    let probe = Self {
                        offset: offset + i,
                        bytes: [byte; 4],
                        len: 1,
                    };
                    if byte.is_ascii_punctuation() {
                        return Some(probe);
                    }
                    fallback.get_or_insert(probe);
                }
            }
            let props = part.properties();
            if props.minimum_len() != props.maximum_len() {
                break;
            }
            offset += props.minimum_len()?;
        }
        fallback
    }
}

/// Incremental deletion for a single decoded byte field.
///
/// All matches refer to the original bytes. For each rule and start offset the
/// regex's normal alternatives and greediness select one range. Delete the
/// union, including overlapping ranges. The output is never scanned again.
/// This byte API does not parse JSON, preserve Unicode scalars or undo writes.
/// Use [Policy::scan] with a separate hold buffer for all-or-nothing denial.
pub type Redactor<'a> = StreamRedactor<&'a Policy>;

/// Single-field state with either a borrowed or a shared compiled policy.
pub struct StreamRedactor<P> {
    policy: P,
    buffer: Vec<u8>,
    // One original byte before the first undecided position, for ASCII boundaries.
    context: usize,
    // A previous match can cover the beginning of the undecided suffix.
    covered: usize,
    failed: bool,
    #[cfg(all(
        target_arch = "aarch64",
        target_feature = "neon",
        target_endian = "little"
    ))]
    // One unresolved literal start, or zero when there is none.
    literal_start: u8,
    #[cfg(all(
        target_arch = "aarch64",
        target_feature = "neon",
        target_endian = "little"
    ))]
    // Logical tail length while the scratch window is active.
    window_len: u8,
}

// Enough for six 64-byte blocks. Never retain a whole block for batching.
const JOIN: usize = 384;

impl Policy {
    /// Start a deletion stream. Reuse the compiled policy across fields.
    ///
    /// ```
    /// use streamredact::Policy;
    /// let policy = Policy::compile(&["private"], &[])?;
    /// let mut output = Vec::new();
    /// let mut r = policy.redactor();
    /// r.push(b"first pri", &mut output)?;
    /// r.push(b"vate second", &mut output)?;
    /// r.finish(&mut output)?;
    /// assert_eq!(output, b"first  second");
    /// # Ok::<(), Box<dyn std::error::Error>>(())
    /// ```
    pub fn redactor(&self) -> Redactor<'_> {
        StreamRedactor::new(self)
    }

    /// Start an independent field that owns a reference to this policy.
    pub fn redactor_shared(self: &std::sync::Arc<Self>) -> StreamRedactor<std::sync::Arc<Self>> {
        StreamRedactor::new(self.clone())
    }
}

impl<P: std::ops::Deref<Target = Policy>> StreamRedactor<P> {
    fn new(policy: P) -> Self {
        let width = policy.overlap;
        Self {
            policy,
            buffer: Vec::with_capacity((width + 1) + JOIN.max(width + 1)),
            context: 0,
            covered: 0,
            failed: false,
            #[cfg(all(
                target_arch = "aarch64",
                target_feature = "neon",
                target_endian = "little"
            ))]
            literal_start: 0,
            #[cfg(all(
                target_arch = "aarch64",
                target_feature = "neon",
                target_endian = "little"
            ))]
            window_len: 0,
        }
    }
}
impl Policy {
    // The regular scanner resolves ties by rule number. For deletion another
    // rule beginning at the same offset may cover more bytes. Restrict tie
    // checks to a single maximum match and one byte of following context.
    pub(crate) fn deletion_range(&self, data: &[u8], at: usize) -> Option<std::ops::Range<usize>> {
        let hit = self.matcher.find(data, at)?;
        let hit = match &self.checked {
            Some(checked) => checked.verify(data, hit)?,
            None => hit,
        };
        let mut end = hit.end;
        if end - hit.start < self.overlap {
            let rules = match (&self.checked, &self.matcher) {
                (Some(c), _) => &c.rules,
                (_, Matcher::Multiple(_, rules) | Matcher::Separate(rules)) => rules,
                (_, Matcher::Identifiers(_)) => return Some(hit.start..end),
            };
            let input = &data[..data.len().min(hit.start.saturating_add(self.overlap + 1))];
            for (i, re) in rules.iter().enumerate() {
                if i == hit.rule {
                    continue;
                }
                if let Some(m) = re.find_at(input, hit.start) {
                    if m.start() == hit.start
                        && m.end() > end
                        && (self.checked.as_ref().is_none_or(|c| c.mask & (1 << i) == 0)
                            || checksum::valid(m.as_bytes()))
                    {
                        end = m.end();
                    }
                }
            }
        }
        Some(hit.start..end)
    }

    // Resolve only match starts in [from, stop). No byte at or past stop
    // may be released, even if we found a match that crosses stop.
    #[inline(always)]
    fn emit<W: Write + ?Sized>(
        &self,
        data: &[u8],
        from: usize,
        stop: usize,
        covered: usize,
        out: &mut W,
    ) -> io::Result<usize> {
        if let Some(fixed) = &self.fixed {
            return fixed.emit(data, from, stop, covered, out);
        }
        if let Some(columns) = &self.columns {
            return columns.emit(data, from, stop, covered, out);
        }
        let mut cursor = from;
        let mut keep = from + covered;
        while cursor < stop {
            let Some(hit) = self.deletion_range(data, cursor) else {
                break;
            };
            if hit.start >= stop {
                break;
            }
            if keep < hit.start {
                out.write_all(&data[keep..hit.start])?;
            }
            keep = keep.max(hit.end);
            cursor = hit.start + 1;
        }
        if keep < stop {
            out.write_all(&data[keep..stop])?;
        }
        Ok(keep.saturating_sub(stop))
    }
}

// Borrow the reader's existing buffer. Only a clean EOF settles the tail.
fn feed_reader(
    source: &mut (impl BufRead + ?Sized),
    mut push: impl FnMut(&[u8]) -> io::Result<()>,
) -> io::Result<()> {
    loop {
        let bytes = match source.fill_buf() {
            Ok([]) => return Ok(()),
            Ok(bytes) => bytes,
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(error),
        };
        push(bytes)?;
        let consumed = bytes.len();
        source.consume(consumed);
    }
}

impl<P: std::ops::Deref<Target = crate::Policy>> StreamRedactor<P> {
    /// Bytes held between calls, including up to one left-context byte.
    pub fn retained_bytes(&self) -> usize {
        #[cfg(all(
            target_arch = "aarch64",
            target_feature = "neon",
            target_endian = "little"
        ))]
        if self.window_len != 0 {
            return self.window_len as usize;
        }
        self.buffer.len()
    }

    /// Feed a fragment and write settled bytes to the same sink on every call.
    /// A failed or interrupted write sequence permanently invalidates this stream.
    #[inline(always)]
    pub fn push<W: Write + ?Sized>(&mut self, data: &[u8], out: &mut W) -> io::Result<()> {
        #[cfg(all(
            target_arch = "aarch64",
            target_feature = "neon",
            target_endian = "little"
        ))]
        if let Ok(block) = <&[u8; 32]>::try_from(data) {
            if !self.failed && self.block32(block, out)? {
                return Ok(());
            }
        }
        self.push_other(data, out)
    }

    #[inline]
    fn push_other<W: Write + ?Sized>(&mut self, data: &[u8], out: &mut W) -> io::Result<()> {
        #[cfg(all(
            target_arch = "aarch64",
            target_feature = "neon",
            target_endian = "little"
        ))]
        {
            self.literal_start = 0;
            self.close_window();
        }

        if self.failed {
            return Err(io::Error::other("redaction stream failed"));
        }
        if data.is_empty() {
            return Ok(());
        }
        self.failed = true;
        #[cfg(all(
            target_arch = "aarch64",
            target_feature = "neon",
            target_endian = "little"
        ))]
        if matches!(data.len(), 1 | 8) && self.covered == 0 && self.context == 1 {
            if let Some((n, ref table)) = self.policy.block {
                if self.buffer.len() == n + 1 && Probe::tiny_absent(data, table) {
                    if data.len() == 1 {
                        self.clean(n, &data[..1], out)?;
                    } else {
                        self.clean(n, &data[..8], out)?;
                    }
                    self.failed = false;
                    return Ok(());
                }
            }
        }
        // When the pending suffix is no longer than the probe offset,
        // a possible match must have its trigger in the new fragment.
        if let Some(probe) = if data.len() > JOIN {
            self.policy.long_probe
        } else {
            self.policy.probe
        } {
            let pending = self.buffer.len() - self.context;
            // A mandatory single byte is cheaper to search for in a long
            // read. Short fragments can still use the more selective probe.
            if data.len() > JOIN {
                if self.covered == 0
                    && pending <= probe.offset
                    && probe.absent_large(&self.policy, data)
                {
                    self.clean(probe.offset, data, out)?;
                    self.failed = false;
                    return Ok(());
                }
            } else {
                if probe.len > 1 && data.len() >= 256 && pending < probe.offset {
                    if let Some(single) = self.policy.long_probe.filter(|p| p.len == 1) {
                        if self.covered == 0 && pending <= single.offset && single.absent(data) {
                            self.clean(single.offset, data, out)?;
                            self.failed = false;
                            return Ok(());
                        }
                    }
                }
                let n = probe.offset;
                #[cfg(all(target_arch = "aarch64", target_feature = "neon"))]
                if self.covered == 0 && pending <= n && probe.quick_absent(data) {
                    self.clean(n, data, out)?;
                    self.failed = false;
                    return Ok(());
                }
                #[cfg(all(
                    target_arch = "aarch64",
                    target_feature = "neon",
                    target_endian = "little"
                ))]
                if (data.len() % 64 == 0 || (16..=32).contains(&data.len()))
                    && (pending == n || pending == self.policy.overlap)
                    && (self.policy.fixed.is_some() || self.policy.columns.is_some())
                    // Give the inlined scanner a constant copy length for 256-byte reads.
                    && if data.len()==256 {
                        self.short(probe, &data[..256],out)?
                    } else {
                        self.short(probe, data, out)?
                    }
                {
                    self.failed = false;
                    return Ok(());
                }
                if self.covered == 0
                    && pending <= n
                    && match &self.policy.fixed {
                        Some(f) => f.absent(probe, &self.buffer[self.context..], data),
                        _ => probe.absent(data),
                    }
                {
                    self.clean(n, data, out)?;
                    self.failed = false;
                    return Ok(());
                }
            }
        }
        let width = self.policy.overlap;
        let mut from = 0;
        if !self.buffer.is_empty() {
            // Resolve small chunks in one scan. For a large chunk, join only
            // enough bytes to settle the old tail and one new start.
            let head = if data.len() <= JOIN.max(width + 1) {
                data.len()
            } else {
                width + 1
            };
            self.buffer.extend_from_slice(&data[..head]);
            let stop = self.buffer.len().saturating_sub(width);
            if stop > self.context {
                self.covered =
                    self.policy
                        .emit(&self.buffer, self.context, stop, self.covered, out)?;
                if head == data.len() {
                    self.buffer.copy_within(stop - 1.., 0);
                    self.buffer.truncate(width + 1);
                    self.context = 1;
                    self.trim(out)?;
                }
            }
            if head == data.len() {
                self.failed = false;
                return Ok(());
            }
            from = 1;
            self.buffer.clear();
        }
        let stop = data.len().saturating_sub(width);
        if stop > from {
            self.covered = self.policy.emit(data, from, stop, self.covered, out)?;
        }
        self.context = usize::from(stop > 0);
        self.buffer.extend_from_slice(&data[stop - self.context..]);
        self.trim(out)?;
        self.failed = false;
        Ok(())
    }

    // Keep one context byte and the pending tail. Short tails fit in
    // the last word of a block, even if it came from a joined read.
    #[inline(always)]
    fn retain_tail(&mut self, n: usize) {
        if n < 8 && self.buffer.len() >= 8 {
            let word = u64::from_le_bytes(*self.buffer.last_chunk::<8>().unwrap()) >> ((7 - n) * 8);
            self.buffer[..8].copy_from_slice(&word.to_le_bytes());
        } else {
            let start = self.buffer.len() - n - 1;
            self.buffer.copy_within(start.., 0);
        }
        self.buffer.truncate(n + 1);
        self.context = 1;
    }

    // A complete small read settles exactly one read's worth of bytes.
    // Keep the input and output lengths constant through the two copies.
    #[inline(always)]
    fn write_block<const L: usize, W: Write + ?Sized>(
        &mut self,
        n: usize,
        data: &[u8; L],
        out: &mut W,
    ) -> io::Result<()> {
        self.buffer.extend_from_slice(data);
        out.write_all(&self.buffer[1..=L])?;
        self.retain_tail(n);
        Ok(())
    }

    #[inline(always)]
    fn clean<W: Write + ?Sized>(&mut self, n: usize, data: &[u8], out: &mut W) -> io::Result<()> {
        let pending = self.buffer.len() - self.context;
        if n == 0 {
            out.write_all(data)?;
            self.buffer.clear();
            self.buffer.push(data[data.len() - 1]);
            self.context = 1;
        } else if data.len() > n {
            if n < 8 && n == pending && self.context == 1 && (8..256).contains(&data.len()) {
                // With a full pending prefix, a clean read releases exactly
                // data.len() bytes. Write them together and save the last
                // n+1 bytes (including left context) from one unaligned word.
                match data.len() {
                    8 => return self.write_block::<8, _>(n, data.try_into().unwrap(), out),
                    16 => return self.write_block::<16, _>(n, data.try_into().unwrap(), out),
                    32 => return self.write_block::<32, _>(n, data.try_into().unwrap(), out),
                    _ => {}
                }
                self.buffer.extend_from_slice(data);
                out.write_all(&self.buffer[1..=data.len()])?;
                self.retain_tail(n);
                return Ok(());
            }
            if pending != 0 {
                out.write_all(&self.buffer[self.context..])?;
            }
            let stop = data.len() - n;
            out.write_all(&data[..stop])?;
            self.buffer.clear();
            if n < 8 && data.len() >= 8 {
                self.buffer
                    .extend_from_slice(data.last_chunk::<8>().unwrap());
                self.retain_tail(n);
            } else {
                self.buffer.extend_from_slice(&data[stop - 1..]);
                self.context = 1;
            }
        } else if data.len() == 1 && pending == n && self.context == 1 {
            out.write_all(&self.buffer[1..2])?;
            // Shift a short suffix with two overlapping word loads. Read
            // both before writing so shared bytes keep their input value.
            let tail = &mut self.buffer[..];
            if (4..=8).contains(&n) {
                let first = *tail[1..].first_chunk::<4>().unwrap();
                let last = *tail.last_chunk::<4>().unwrap();
                tail[..4].copy_from_slice(&first);
                tail[n - 4..n].copy_from_slice(&last);
            } else {
                tail.copy_within(1.., 0);
            }
            tail[n] = data[0];
        } else {
            // A tiny read may only settle bytes in the previous suffix.
            if pending + data.len() > n {
                let stop = self.buffer.len() + data.len() - n;
                out.write_all(&self.buffer[self.context..stop])?;
                self.buffer.drain(..stop - 1);
                self.context = 1;
            }
            self.buffer.extend_from_slice(data);
        }
        Ok(())
    }

    fn trim<W: Write + ?Sized>(&mut self, out: &mut W) -> io::Result<()> {
        // A single hit must not force every later clean chunk down the
        // general path. Settle the tail if it contains no possible probe.
        if let Some(probe) = self.policy.probe {
            let n = probe.offset;
            if self.buffer.len() > self.context + n
                && probe.absent(&self.buffer[self.context + n..])
            {
                let end = self.buffer.len() - n;
                let keep = self.context + self.covered;
                if keep < end {
                    out.write_all(&self.buffer[keep..end])?;
                }
                self.covered = keep.saturating_sub(end);
                self.context = 1;
                self.buffer.drain(..end - 1);
            }
        }
        Ok(())
    }
    /// Delete matches from a buffered source through EOF, then finish this field.
    /// Use the same sink as any previous pushes. The caller owns flushing.
    /// Read or write errors discard pending bytes. Earlier output cannot be recalled.
    ///
    /// ```
    /// use streamredact::Policy;
    /// let policy = Policy::compile(&["DEMO-[0-9]{6}"], &[])?;
    /// let mut input = &b"ticket DEMO-123456 closed"[..];
    /// let mut output = Vec::new();
    /// policy.redactor().copy_from(&mut input, &mut output)?;
    /// assert_eq!(output, b"ticket  closed");
    /// # Ok::<(), Box<dyn std::error::Error>>(())
    /// ```
    pub fn copy_from(
        mut self,
        source: &mut (impl BufRead + ?Sized),
        out: &mut (impl Write + ?Sized),
    ) -> io::Result<()> {
        if self.failed {
            return Err(io::Error::other("redaction stream failed"));
        }
        feed_reader(source, |bytes| self.push(bytes, out))?;
        self.finish(out)
    }

    /// Settle the final word boundary and emit the remaining clean bytes.
    /// This consumes the stream and does not flush or close the caller's sink.
    pub fn finish<W: Write + ?Sized>(self, out: &mut W) -> io::Result<()> {
        if self.failed {
            return Err(io::Error::other("redaction stream failed"));
        }
        let end = self.retained_bytes();
        self.policy
            .emit(&self.buffer[..end], self.context, end, self.covered, out)?;
        Ok(())
    }
}

/// A bounded field writer that replaces each overlapping group once.
/// Adjacent matches produce separate markers. Inserted bytes are never scanned.
pub struct Replacer {
    policy: std::sync::Arc<Policy>,
    marker: Vec<u8>,
    buffer: Vec<u8>,
    context: usize,
    covered: usize,
    groups: u64,
    failed: bool,
}

impl Policy {
    /// Use a fixed marker instead of deleting matches. For deletion use
    /// [Self::redactor]. Literal, decimal and column plans reuse the deletion matcher.
    pub fn replacer_shared(self: &std::sync::Arc<Self>, marker: &[u8]) -> Replacer {
        Replacer {
            policy: self.clone(),
            marker: marker.to_vec(),
            buffer: Vec::with_capacity(crate::WINDOW + self.overlap + 1),
            context: 0,
            covered: 0,
            groups: 0,
            failed: false,
        }
    }
}

impl Replacer {
    /// Original input held between pushes, including left context.
    pub fn retained_bytes(&self) -> usize {
        self.buffer.len()
    }

    /// Number of markers written so far.
    pub fn replacements(&self) -> u64 {
        self.groups
    }

    /// Write settled bytes and markers in input order. A failed write is terminal.
    pub fn push(&mut self, data: &[u8], out: &mut (impl Write + ?Sized)) -> io::Result<()> {
        if self.failed {
            return Err(io::Error::other("replacement stream failed"));
        }
        for chunk in data.chunks(crate::WINDOW) {
            self.buffer.extend_from_slice(chunk);
            let stop = self.buffer.len().saturating_sub(self.policy.overlap);
            if stop > self.context {
                self.emit(stop, out)?;
                self.buffer.drain(..stop - 1);
                self.context = 1;
            }
        }
        Ok(())
    }

    /// Replace through EOF and finish the field. Returns the total marker count,
    /// including previous pushes. Use the same sink throughout and flush it yourself.
    /// Read or write errors discard pending bytes. Earlier output cannot be recalled.
    pub fn copy_from(
        mut self,
        source: &mut (impl BufRead + ?Sized),
        out: &mut (impl Write + ?Sized),
    ) -> io::Result<u64> {
        if self.failed {
            return Err(io::Error::other("replacement stream failed"));
        }
        feed_reader(source, |bytes| self.push(bytes, out))?;
        self.finish(out)
    }

    /// Resolve end-of-field matches and return the total number of markers.
    pub fn finish(mut self, out: &mut (impl Write + ?Sized)) -> io::Result<u64> {
        self.emit(self.buffer.len(), out)?;
        Ok(self.groups)
    }

    fn emit<W: Write + ?Sized>(&mut self, stop: usize, out: &mut W) -> io::Result<()> {
        if self.failed {
            return Err(io::Error::other("replacement stream failed"));
        }
        self.failed = true;
        let marker = |sink: &mut W| {
            sink.write_all(&self.marker)?;
            self.groups = self.groups.saturating_add(1);
            Ok(())
        };
        self.covered =
            self.policy
                .emit_marked(&self.buffer, self.context..stop, self.covered, out, marker)?;
        self.failed = false;
        Ok(())
    }
}

impl Policy {
    /// Replace overlapping groups in a complete borrowed field. Returns the
    /// marker count. As with [Replacer], a write error may leave partial output.
    /// Stage the output privately if it needs a final check before release.
    ///
    /// ```
    /// use streamredact::Policy;
    /// let policy = Policy::compile(&["abc", "bcd"], &[]).unwrap();
    /// let mut output = Vec::new();
    /// let count = policy.replace_field(b"abcdabc!", b"*", &mut output).unwrap();
    /// assert_eq!(count, 2);
    /// assert_eq!(output, b"**!");
    /// ```
    pub fn replace_field<W: Write + ?Sized>(
        &self,
        data: &[u8],
        marker: &[u8],
        out: &mut W,
    ) -> io::Result<u64> {
        let mut groups = 0u64;
        let mut write_marker = |sink: &mut W| {
            sink.write_all(marker)?;
            groups = groups.saturating_add(1);
            Ok(())
        };
        if self.fixed.is_some() || self.columns.is_some() {
            self.emit_marked(data, 0..data.len(), 0, out, write_marker)?;
        } else {
            // Bound repeated searches for mixed policies. Borrow one byte
            // of left context and the normal lookahead at each boundary.
            let mut covered = 0;
            for from in (0..data.len()).step_by(crate::WINDOW) {
                let base = from.saturating_sub(1);
                let stop = (from + crate::WINDOW).min(data.len());
                let end = (stop + self.overlap).min(data.len());
                covered = self.emit_marked(
                    &data[base..end],
                    from - base..stop - base,
                    covered,
                    out,
                    &mut write_marker,
                )?;
            }
        }
        Ok(groups)
    }

    fn emit_marked<W: Write + ?Sized>(
        &self,
        data: &[u8],
        starts: std::ops::Range<usize>,
        covered: usize,
        out: &mut W,
        mut marker: impl FnMut(&mut W) -> io::Result<()>,
    ) -> io::Result<usize> {
        let std::ops::Range {
            start: from,
            end: stop,
        } = starts;
        if let Some(fixed) = &self.fixed {
            return fixed.emit_with(data, from, stop, covered, out, marker);
        }
        if let Some(columns) = &self.columns {
            return columns.emit_with(data, from, stop, covered, out, marker);
        }
        let mut cursor = from;
        let mut keep = cursor + covered;
        while cursor < stop {
            let Some(hit) = self.deletion_range(data, cursor) else {
                break;
            };
            if hit.start >= stop {
                break;
            }
            // Starts inside the preceding range can extend it across pushes.
            if hit.start >= keep {
                out.write_all(&data[keep..hit.start])?;
                marker(out)?;
            }
            keep = keep.max(hit.end);
            cursor = hit.start + 1;
        }
        if keep < stop {
            out.write_all(&data[keep..stop])?;
        }
        Ok(keep.saturating_sub(stop))
    }
}

/// Stage output from one push or finish and resume partial nonblocking writes.
/// Use one instance per field and bound the input chunk size. Drain before the
/// next stage. After a failed stage abandon the field.
#[derive(Default)]
pub struct PendingOutput {
    bytes: Vec<u8>,
    sent: usize,
    failed: bool,
}

impl PendingOutput {
    /// Maximum retained staging capacity after a successful drain.
    pub const REUSE_LIMIT: usize = 64 * 1024;

    fn reset_buffer(&mut self) {
        self.sent = 0;
        if self.bytes.capacity() > Self::REUSE_LIMIT {
            self.bytes = Vec::new();
        } else {
            self.bytes.clear();
        }
    }

    /// Current allocation, including sent bytes until the next completed drain.
    pub fn capacity(&self) -> usize {
        self.bytes.capacity()
    }

    fn check(&self) -> io::Result<()> {
        if self.failed {
            return Err(io::Error::other("pending output failed"));
        }
        Ok(())
    }

    /// Accept input exactly once. A busy buffer rejects the operation without calling it.
    pub fn stage<T>(
        &mut self,
        operation: impl FnOnce(&mut Vec<u8>) -> io::Result<T>,
    ) -> io::Result<T> {
        self.check()?;
        if self.remaining() != 0 {
            return Err(io::ErrorKind::WouldBlock.into());
        }
        self.sent = 0;
        self.bytes.clear();
        self.failed = true;
        let result = operation(&mut self.bytes);
        self.failed = result.is_err();
        if self.failed || self.bytes.is_empty() {
            self.reset_buffer();
        }
        result
    }

    /// Bytes the writer has not yet accepted.
    pub fn remaining(&self) -> usize {
        self.bytes.len() - self.sent
    }

    /// On WouldBlock, wait for readiness and call this again with the same writer.
    /// A successful drain does not flush the underlying writer.
    pub fn drain_to(&mut self, writer: &mut (impl Write + ?Sized)) -> io::Result<()> {
        self.check()?;
        while self.remaining() != 0 {
            match writer.write(&self.bytes[self.sent..]) {
                Ok(0) => return Err(io::ErrorKind::WriteZero.into()),
                Ok(n) if n <= self.remaining() => self.sent += n,
                Ok(_) => return Err(io::ErrorKind::InvalidData.into()),
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) => return Err(e),
            }
        }
        self.reset_buffer();
        Ok(())
    }
}
