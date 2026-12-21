//! All accepted bytes in a column share the bits selected by mask.
//! A failed comparison rules out the start. Passing both comparisons
//! only schedules the full verifier.
use std::io;

#[derive(Clone, Copy)]
pub(crate) struct Column {
    at: usize,
    expected: u8,
    mask: u8,
}

impl Column {
    pub fn new(at: usize, expected: u8, mask: u8) -> Self {
        Self { at, expected, mask }
    }
    pub fn common(at: usize, bytes: impl Iterator<Item = u8>) -> Option<Self> {
        let mut it = bytes;
        let expected = it.next()?;
        let mask = it.fold(255, |mask, b| mask & !(b ^ expected));
        Some(Self::new(at, expected, mask))
    }
    pub fn accepts(&self, data: &[u8], start: usize) -> bool {
        (data[start + self.at] ^ self.expected) & self.mask == 0
    }
    pub fn score(&self) -> u32 {
        self.mask.count_ones()
    }
    #[inline(always)]
    fn mismatches(&self, bytes: &[u8]) -> u64 {
        (u64::from_le_bytes(bytes.try_into().unwrap()) ^ u64::from_le_bytes([self.expected; 8]))
            & u64::from_le_bytes([self.mask; 8])
    }
}

pub(crate) struct Screen(pub Column, pub Column);

impl Screen {
    // Keep filtering independent of key lookups and writer calls. Flush
    // bounded batches in original order, including overlapping starts.
    #[inline]
    pub fn batches(
        &self,
        data: &[u8],
        from: usize,
        limit: usize,
        mut process: impl FnMut(&[usize]) -> io::Result<()>,
    ) -> io::Result<()> {
        let mut positions = [0usize; 32];
        let mut n = 0;
        self.scan::<io::Error>(data, from, limit, |pos| {
            positions[n] = pos;
            n += 1;
            if n == positions.len() {
                process(&positions)?;
                n = 0;
            }
            Ok(())
        })?;
        process(&positions[..n])
    }

    #[inline]
    pub fn scan<E>(
        &self,
        data: &[u8],
        from: usize,
        limit: usize,
        mut visit: impl FnMut(usize) -> Result<(), E>,
    ) -> Result<(), E> {
        const LOW: u64 = 0x7f7f7f7f7f7f7f7f;
        let Self(a, b) = self;
        let x = &data[from + a.at..limit + a.at];
        let y = &data[from + b.at..limit + b.at];
        let mut cursor = from;
        #[cfg(all(
            target_arch = "aarch64",
            target_feature = "neon",
            target_endian = "little"
        ))]
        {
            use std::arch::aarch64::*;
            for (xs, ys) in x.chunks_exact(64).zip(y.chunks_exact(64)) {
                // SAFETY: Each 64-byte block contains four unaligned 16-byte
                // loads. NEON is enabled at compile time. Each matching byte
                // contributes one distinct bit within a group of eight.
                let mut hits = unsafe {
                    let select = |pos: usize| {
                        let first = vandq_u8(
                            veorq_u8(vld1q_u8(xs.as_ptr().add(pos)), vdupq_n_u8(a.expected)),
                            vdupq_n_u8(a.mask),
                        );
                        let second = vandq_u8(
                            veorq_u8(vld1q_u8(ys.as_ptr().add(pos)), vdupq_n_u8(b.expected)),
                            vdupq_n_u8(b.mask),
                        );
                        let matched = vceqzq_u8(vorrq_u8(first, second));
                        vandq_u8(
                            matched,
                            vreinterpretq_u8_u64(vdupq_n_u64(0x8040201008040201)),
                        )
                    };
                    let lo = vpaddq_u8(select(0), select(16));
                    let hi = vpaddq_u8(select(32), select(48));
                    let groups = vpaddq_u8(lo, hi);
                    vget_lane_u64::<0>(vreinterpret_u64_u8(vpadd_u8(
                        vget_low_u8(groups),
                        vget_high_u8(groups),
                    )))
                };
                while hits != 0 {
                    visit(cursor + hits.trailing_zeros() as usize)?;
                    hits &= hits - 1;
                }
                cursor += 64;
            }
        }
        let done = cursor - from;
        for (xs, ys) in x[done..].chunks_exact(8).zip(y[done..].chunks_exact(8)) {
            let diff = a.mismatches(xs) | b.mismatches(ys);
            // Clear high bits before adding so a carry cannot cross lanes.
            let mut hits = !(((diff & LOW) + LOW) | diff | LOW);
            while hits != 0 {
                visit(cursor + hits.trailing_zeros() as usize / 8)?;
                hits &= hits - 1;
            }
            cursor += 8;
        }
        for i in cursor..limit {
            if a.accepts(data, i) && b.accepts(data, i) {
                visit(i)?;
            }
        }
        Ok(())
    }
}

// Aggregate sixteen independent comparisons before crossing back from NEON.
// Small fragments and the remainder use the normal byte search.
#[cfg(all(target_arch = "aarch64", target_feature = "neon"))]
#[inline]
pub(super) fn contains(byte: u8, data: &[u8]) -> bool {
    let tail = matching_blocks::<false>(byte, &[0; 16], data);
    tail.is_none_or(|bytes| memchr::memchr(byte, bytes).is_some())
}

#[cfg(all(
    target_arch = "aarch64",
    target_feature = "neon",
    target_endian = "little"
))]
pub(super) fn table_absent(table: &[u8; 16], probe: super::Probe, data: &[u8]) -> bool {
    matching_blocks::<true>(0, table, data)
        .is_some_and(|tail| tail.is_empty() || probe.absent(tail))
}

#[cfg(all(target_arch = "aarch64", target_feature = "neon"))]
#[inline(always)]
fn matching_blocks<'a, const MULTIPLE: bool>(
    byte: u8,
    table: &[u8; 16],
    data: &'a [u8],
) -> Option<&'a [u8]> {
    use std::arch::aarch64::*;
    let mut blocks = data.chunks_exact(256);
    for block in &mut blocks {
        // SAFETY: The target has NEON, all sixteen loads stay within
        // the 256-byte chunk and do not require aligned pointers.
        // The lookup table is exactly one vector of 16 bytes.
        let any = unsafe {
            let test = |i: usize| {
                let bytes = vld1q_u8(block.as_ptr().add(i));
                let expected = if MULTIPLE {
                    vqtbl1q_u8(vld1q_u8(table.as_ptr()), vandq_u8(bytes, vdupq_n_u8(15)))
                } else {
                    vdupq_n_u8(byte)
                };
                vceqq_u8(bytes, expected)
            };
            let a = vorrq_u8(test(0), test(16));
            let b = vorrq_u8(test(32), test(48));
            let c = vorrq_u8(test(64), test(80));
            let d = vorrq_u8(test(96), test(112));
            let e = vorrq_u8(test(128), test(144));
            let f = vorrq_u8(test(160), test(176));
            let g = vorrq_u8(test(192), test(208));
            let h = vorrq_u8(test(224), test(240));
            vmaxvq_u8(vorrq_u8(
                vorrq_u8(vorrq_u8(a, b), vorrq_u8(c, d)),
                vorrq_u8(vorrq_u8(e, f), vorrq_u8(g, h)),
            ))
        };
        if any != 0 {
            return None;
        }
    }
    Some(blocks.remainder())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(all(
        target_arch = "aarch64",
        target_feature = "neon",
        target_endian = "little"
    ))]
    #[test]
    fn wide_lookup_matches_scalar_membership_in_every_lane() {
        let probe = super::super::Probe {
            offset: 1,
            bytes: *b"@-:#",
            len: 4,
        };
        let table = probe.table().unwrap();
        let mut data = [0xff; 513];
        for byte in 0..=255 {
            data.fill(byte);
            assert_eq!(
                table_absent(&table, probe, &data),
                !probe.bytes.contains(&byte)
            );
        }
        data.fill(0xff);
        for i in 0..data.len() {
            data[i] = probe.bytes[i % 4];
            assert!(!table_absent(&table, probe, &data), "lane {i}");
            data[i] = 0xff;
        }
    }

    #[test]
    fn bitmap_preserves_lane_order_for_every_tail_and_alignment() {
        let data: Vec<u8> = (0..256).map(|i| (i * 197 + 17) as u8).collect();
        for (x, y) in [(0, 0), (0xf0, 0x01), (0x22, 0xa0), (0x80, 0x80), (0xff, 0)] {
            let screen = Screen(Column::new(1, 0x61, x), Column::new(6, 0x93, y));
            for from in 0..16 {
                for size in 0..=192 {
                    let mut found = vec![];
                    screen
                        .scan::<()>(&data, from, from + size, |pos| {
                            found.push(pos);
                            Ok(())
                        })
                        .unwrap();
                    let expected: Vec<_> = (from..from + size)
                        .filter(|&i| (data[i + 1] ^ 0x61) & x == 0 && (data[i + 6] ^ 0x93) & y == 0)
                        .collect();
                    assert_eq!(found, expected);
                }
            }
        }
    }
}
