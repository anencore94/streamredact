//! Short, equal-width ASCII literals with an optional bounded decimal suffix.
//! A candidate must have the right delimiter or a compatible letter and
//! digit at known offsets. All other layouts use the regular matcher.
use super::{
    Probe,
    screen::{Column, Screen},
};
use std::io::{self, Write};

pub(crate) struct Fixed {
    #[cfg(all(
        target_arch = "aarch64",
        target_feature = "neon",
        target_endian = "little"
    ))]
    pub(super) table: Option<[u8; 16]>,
    offset: usize,
    byte: u8,
    filter: u8,
    screen: Option<Screen>,
    check_letters: u64,
    // Foldable leading letters share one bit per ASCII letter.
    initials: u32,
    keys: Box<[u64]>,
    multiplier: u64,
    shift: u32,
    mask: u64,
    fold: u64,
    prefix: usize,
    min_digits: usize,
    max_digits: usize,
}

// A single final class of word characters disjoint from digits. This keeps
// decimal runs unambiguous even when their length varies. Delegate ranges
// and default ASCII case folding to the same parser as the regular matcher.
fn letters(class: &str) -> Option<u64> {
    use regex_syntax::hir::{Class, HirKind};
    if class.is_empty() {
        return Some(0);
    }
    let inner = class.strip_prefix('[')?.strip_suffix(']')?;
    if !inner.bytes().all(|b| word(b) || b == b'-') {
        return None;
    }
    let parsed = regex_syntax::ParserBuilder::new()
        .utf8(false)
        .unicode(false)
        .case_insensitive(true)
        .build()
        .parse(class)
        .ok()?;
    let HirKind::Class(Class::Bytes(set)) = parsed.kind() else {
        return None;
    };
    let mut mask = 0;
    for range in set.ranges() {
        for b in range.start()..=range.end() {
            if !b.is_ascii_alphabetic() && b != b'_' {
                return None;
            }
            mask |= 1 << (b - 64);
        }
    }
    (mask != 0).then_some(mask)
}

fn split(pattern: &str) -> Option<(&[u8], usize, usize, u64)> {
    let (s, low, high, check_letters) = if let Some(id) = pattern.strip_prefix(r"\b") {
        let (head, tail) = id.strip_suffix(r"\b")?.split_once("[0-9]{")?;
        let (count, suffix) = tail.split_once('}')?;
        if !word(*head.as_bytes().first()?) {
            return None;
        }
        let parse = |s: &str| {
            if !s.bytes().all(|b| b.is_ascii_digit()) {
                return None;
            }
            s.parse::<usize>().ok()
        };
        let (min, max) = count.split_once(',').unwrap_or((count, count));
        let (lo, hi) = (parse(min)?, parse(max)?);
        if lo == 0 || lo > hi || hi > 64 {
            return None;
        }
        (head, lo, hi, letters(suffix)?)
    } else {
        (pattern, 0, 0, 0)
    };
    if !(1..=8).contains(&s.len()) || !s.bytes().all(|b| word(b) || b"-:/#@!=,".contains(&b)) {
        return None;
    }
    Some((s.as_bytes(), low, high, check_letters))
}

fn word(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

fn pack(bytes: &[u8]) -> u64 {
    let mut little = [0; 8];
    little[..bytes.len()].copy_from_slice(bytes);
    u64::from_le_bytes(little)
}

impl Fixed {
    pub(crate) fn compile(rules: &[String], probe: Option<Probe>) -> Option<Box<Self>> {
        let probe = probe?;
        let (first, min_digits, max_digits, check_letters) = split(rules.first()?)?;
        let prefix = first.len();
        let multiple = probe.len != 1;
        if probe.offset >= prefix || (multiple && min_digits == 0) {
            return None;
        }
        let size = (rules.len() * 4).next_power_of_two();
        let mut table = Self {
            #[cfg(all(
                target_arch = "aarch64",
                target_feature = "neon",
                target_endian = "little"
            ))]
            table: probe.table(),
            offset: probe.offset,
            byte: probe.bytes[0],
            filter: u8::MAX,
            screen: None,
            check_letters,
            initials: 0,
            keys: vec![0; size].into_boxed_slice(),
            multiplier: 0x9e3779b97f4a7c15,
            shift: 64 - size.trailing_zeros(),
            mask: u64::MAX >> (8 * (8 - prefix)),
            fold: 0,
            prefix,
            min_digits,
            max_digits,
        };
        let mut common = [u8::MAX; 8];
        let mut collisions = false;
        for (index, rule) in rules.iter().enumerate() {
            let (bytes, min, max, suffix) = split(rule)?;
            if bytes.len() != prefix
                || (min, max) != (min_digits, max_digits)
                || suffix != check_letters
                || (!multiple && bytes[probe.offset] != probe.bytes[0])
            {
                return None;
            }
            if bytes[0].is_ascii_alphabetic() {
                table.initials |= 1 << (bytes[0] & 31);
            }
            let mut fold = 0;
            for (i, b) in bytes.iter().enumerate() {
                if b.is_ascii_alphabetic() {
                    fold |= 0x20 << (8 * i);
                    common[i] &= !0x20;
                }
                common[i] &= !(b ^ first[i]);
            }
            if index != 0 && table.fold != fold {
                return None;
            }
            table.fold = fold;
            let key = pack(bytes) | fold;
            let slot = table.slot(key);
            collisions |= slot != table.index(key);
            table.keys[slot] = key;
        }
        if collisions {
            table.spread();
        }
        if multiple {
            // Pick the most selective common column when delimiters vary.
            // Every bit that differs between patterns or cases is ignored.
            let (i, &bits) = common[..prefix]
                .iter()
                .enumerate()
                .max_by_key(|(_, bits)| bits.count_ones())?;
            table.offset = i;
            table.byte = first[i];
            table.filter = bits;
        }
        if min_digits > 0 || (prefix > 1 && table.offset != prefix - 1) {
            let primary = Column::new(table.offset, table.byte, table.filter);
            let other = if min_digits == 0 {
                Column::new(prefix - 1, first[prefix - 1], common[prefix - 1])
            } else if table.offset != 0
                && (multiple || min_digits != max_digits || check_letters != 0)
            {
                Column::new(0, first[0], common[0])
            } else {
                Column::new(prefix + min_digits - 1, b'0', 0xf0)
            };
            table.screen = Some(Screen(primary, other));
        }
        Some(Box::new(table))
    }

    // Retry a bounded number of odd multipliers at compile time. Keep
    // the original layout unless a replacement needs no probing at all.
    fn spread(&mut self) {
        let mut trial = vec![0; self.keys.len()].into_boxed_slice();
        let original = self.multiplier;
        'candidate: for factor in (3..=129).step_by(2) {
            self.multiplier = original.wrapping_mul(factor);
            trial.fill(0);
            for &key in self.keys.iter().filter(|&&k| k != 0) {
                let slot = self.index(key);
                if trial[slot] != 0 {
                    continue 'candidate;
                }
                trial[slot] = key;
            }
            self.keys = trial;
            return;
        }
        self.multiplier = original;
    }

    #[inline]
    fn index(&self, key: u64) -> usize {
        (key.wrapping_mul(self.multiplier) >> self.shift) as usize
    }

    // Multiplicative hashing with exact key comparisons. Zero cannot be
    // a compiled key. At most one quarter of the table is occupied.
    #[inline]
    fn slot(&self, key: u64) -> usize {
        let mut slot = self.index(key);
        while self.keys[slot] != 0 && self.keys[slot] != key {
            slot = (slot + 1) & (self.keys.len() - 1);
        }
        slot
    }

    #[cfg(all(
        target_arch = "aarch64",
        target_feature = "neon",
        target_endian = "little"
    ))]
    #[inline]
    pub(super) fn literal(&self) -> bool {
        self.max_digits == 0
    }
    #[inline(always)]
    pub(super) fn matches_key(&self, tail: &[u8]) -> bool {
        let raw = if let Some(head) = tail.first_chunk::<8>() {
            u64::from_le_bytes(*head) & self.mask
        } else {
            pack(&tail[..self.prefix])
        };
        // Fold only columns containing letters in every key.
        let key = raw | self.fold;
        key != 0 && self.keys[self.slot(key)] == key
    }

    #[inline(always)]
    pub(super) fn match_end(&self, data: &[u8], start: usize) -> Option<usize> {
        // Formatting punctuation is frequent in logs. Reject a missing
        // decimal suffix before doing a dictionary lookup.
        if self.min_digits != 0 && !data[start + self.prefix + self.min_digits - 1].is_ascii_digit()
        {
            return None;
        }
        if self.check_letters != 0
            && self.min_digits == self.max_digits
            && (data[start + self.prefix + self.min_digits] & 0xc0) != 0x40
        {
            return None;
        }
        if !self.matches_key(&data[start..]) {
            return None;
        }
        let mut end = start + self.prefix;
        if self.max_digits == 0 {
            return Some(end);
        }
        if start > 0 && word(data[start - 1]) {
            return None;
        }
        // A shorter decimal run cannot end on a word boundary when another
        // digit follows. This is also true for a run longer than the limit.
        let digits = &data[end..];
        if let Some(bytes) = digits.first_chunk::<8>().filter(|_| self.max_digits <= 8) {
            // Each byte is decimal iff its high nibble is 3 and adding
            // six to its low nibble does not set bit 4. No lane can carry.
            let x = u64::from_le_bytes(*bytes);
            let low = x & 0x0f0f0f0f0f0f0f0f;
            let bad = ((x ^ 0x3030303030303030) & 0xf0f0f0f0f0f0f0f0)
                | ((low + 0x0606060606060606) & 0x1010101010101010);
            let count = bad.trailing_zeros() as usize / 8;
            if count < self.min_digits {
                return None;
            }
            end += count.min(self.max_digits);
        } else {
            let required = end + self.min_digits;
            if !data[end..required].iter().all(u8::is_ascii_digit) {
                return None;
            }
            let limit = (end + self.max_digits).min(data.len());
            end = required;
            while end < limit && data[end].is_ascii_digit() {
                end += 1;
            }
        }
        if self.check_letters != 0 {
            let letter = *data.get(end)?;
            if !(64..128).contains(&letter) || self.check_letters & (1 << (letter - 64)) == 0 {
                return None;
            }
            end += 1;
        }
        if data.get(end).is_some_and(|&b| word(b)) {
            return None;
        }
        Some(end)
    }

    // When the previous suffix is short enough, every possible start
    // needs a trigger in this fragment. Reject impossible decimal runs
    // without moving a pending prefix through the join buffer.
    #[inline]
    pub(super) fn absent(&self, probe: Probe, pending: &[u8], data: &[u8]) -> bool {
        // A long run of lookalikes is cheaper to filter in parallel
        // during emission than to enumerate one trigger at a time here.
        if self.min_digits == 0 || probe.len != 1 || data.len() >= 4096 {
            return probe.absent(data);
        }
        let first = self.offset - pending.len();
        if first >= data.len() {
            return true;
        }
        #[cfg(all(target_arch = "aarch64", target_feature = "neon"))]
        if data.len() >= 512 && !super::screen::contains(self.byte, &data[first..]) {
            return true;
        }
        memchr::memchr_iter(self.byte, &data[first..]).all(|pos| self.reject(pending, data, pos))
    }

    // pos is the start relative to pending followed by data. A missing
    // digit still needs more input unless the first letter already differs.
    #[inline(always)]
    pub(super) fn reject(&self, pending: &[u8], data: &[u8], pos: usize) -> bool {
        if self.min_digits == 0 {
            return false;
        }
        let digit = self.prefix + self.min_digits - 1 - pending.len();
        if data.get(pos + digit).is_some_and(|b| !b.is_ascii_digit()) {
            return true;
        }
        let byte = if pos < pending.len() {
            pending[pos]
        } else {
            data[pos - pending.len()]
        };
        self.initials != 0
            && (!byte.is_ascii_alphabetic() || (self.initials & (1 << (byte & 31))) == 0)
    }

    // Long fragments with several triggers are often runs of near misses.
    // Test the same required digit in each candidate. If it is missing the
    // start must stay pending. On tiny fragments the head can still rule
    // out candidates whose digits have not arrived yet.
    #[cfg(all(
        target_arch = "aarch64",
        target_feature = "neon",
        target_endian = "little"
    ))]
    #[inline]
    pub(super) fn reject_batch(&self, pending: &[u8], data: &[u8], positions: &[u16]) -> bool {
        if data.len() <= 32 {
            return positions
                .iter()
                .all(|&pos| self.reject(pending, data, usize::from(pos)));
        }
        if self.min_digits == 0 {
            return false;
        }
        let digit = self.prefix + self.min_digits - 1 - pending.len();
        if self.check_letters != 0 && self.min_digits == self.max_digits {
            // The final class only contains ASCII letters or underscore.
            return positions.iter().all(|&pos| {
                let at = usize::from(pos) + digit;
                data.get(at).is_some_and(|b| !b.is_ascii_digit())
                    || data.get(at + 1).is_some_and(|b| b & 0xc0 != 0x40)
            });
        }
        positions.iter().all(|&pos| {
            data.get(usize::from(pos) + digit)
                .is_some_and(|b| !b.is_ascii_digit())
        })
    }

    pub(super) fn emit<W: Write + ?Sized>(
        &self,
        data: &[u8],
        from: usize,
        stop: usize,
        covered: usize,
        out: &mut W,
    ) -> io::Result<usize> {
        self.emit_with(data, from, stop, covered, out, |_| Ok(()))
    }

    pub(super) fn emit_with<W: Write + ?Sized>(
        &self,
        data: &[u8],
        from: usize,
        stop: usize,
        covered: usize,
        out: &mut W,
        mut marker: impl FnMut(&mut W) -> io::Result<()>,
    ) -> io::Result<usize> {
        let width = self.prefix + self.min_digits + usize::from(self.check_letters != 0);
        let limit = stop.min((data.len() + 1).saturating_sub(width));
        let mut keep = from + covered;
        let mut remove = |start: usize| -> io::Result<()> {
            if let Some(end) = self.match_end(data, start) {
                if keep < start {
                    out.write_all(&data[keep..start])?;
                }
                if keep <= start {
                    marker(out)?;
                }
                keep = keep.max(end);
            }
            Ok(())
        };
        if from < limit {
            // Decimal policies can reject noisy delimiters with a second column.
            // Plain literals benefit from the byte search at lower densities.
            if let Some(screen) = self.screen.as_ref().filter(|screen| {
                if limit - from <= super::JOIN || self.filter != u8::MAX {
                    return true;
                }
                let sample = &data[from + self.offset..][..256];
                let mut triggers = memchr::memchr_iter(self.byte, sample);
                let Some(pos) = triggers.next() else {
                    return false;
                };
                if self.min_digits == 0 && screen.1.accepts(data, from + pos) {
                    return triggers.next().is_some_and(|next| next < 128);
                }
                triggers.next().is_some()
            }) {
                screen.batches(data, from, limit, |positions| {
                    for &pos in positions {
                        remove(pos)?;
                    }
                    Ok(())
                })?;
            } else {
                for pos in
                    memchr::memchr_iter(self.byte, &data[from + self.offset..limit + self.offset])
                {
                    remove(from + pos)?;
                }
            }
        }
        if keep < stop {
            out.write_all(&data[keep..stop])?;
        }
        Ok(keep.saturating_sub(stop))
    }
}
