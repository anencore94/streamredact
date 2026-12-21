//! Shared JSON string escape and UTF-16 surrogate-pair decoding.

#[derive(Clone, Copy)]
pub(super) enum Escape {
    None,
    AfterSlash,
    Hex {
        digits: u8,
        unit: u16,
        high: Option<u16>,
    },
    PairSlash(u16),
    PairU(u16),
}

impl Escape {
    fn hex(high: Option<u16>) -> Self {
        Self::Hex {
            digits: 0,
            unit: 0,
            high,
        }
    }

    pub(super) fn advance(&mut self, byte: u8) -> Result<Option<char>, ()> {
        let mut decoded = None;
        *self = match *self {
            Self::AfterSlash if byte == b'u' => Self::hex(None),
            Self::AfterSlash => {
                decoded = Some(short_escape(byte).ok_or(())?);
                Self::None
            }
            Self::Hex { digits, unit, high } => {
                let nibble = char::from(byte).to_digit(16).ok_or(())? as u16;
                let unit = (unit << 4) | nibble;
                if digits < 3 {
                    Self::Hex {
                        digits: digits + 1,
                        unit,
                        high,
                    }
                } else if let Some(high) = high {
                    decoded = Some(pair(high, unit).ok_or(())?);
                    Self::None
                } else if (0xd800..=0xdbff).contains(&unit) {
                    Self::PairSlash(unit)
                } else {
                    decoded = Some(char::from_u32(u32::from(unit)).ok_or(())?);
                    Self::None
                }
            }
            Self::PairSlash(high) if byte == b'\\' => Self::PairU(high),
            Self::PairU(high) if byte == b'u' => Self::hex(Some(high)),
            _ => return Err(()),
        };
        Ok(decoded)
    }
}

/// A short JSON escape never decodes to NUL, so zero denotes an invalid code.
pub(super) fn short_escape(byte: u8) -> Option<char> {
    const TABLE: [u8; 256] = {
        let mut codes = [0; 256];
        codes[b'"' as usize] = b'"';
        codes[b'/' as usize] = b'/';
        codes[b'\\' as usize] = b'\\';
        codes[b'b' as usize] = 8;
        codes[b'f' as usize] = 12;
        codes[b'n' as usize] = b'\n';
        codes[b'r' as usize] = b'\r';
        codes[b't' as usize] = b'\t';
        codes
    };
    let value = TABLE[byte as usize];
    (value != 0).then_some(char::from(value))
}

fn pair(high: u16, low: u16) -> Option<char> {
    if !(0xdc00..=0xdfff).contains(&low) {
        return None;
    }
    let scalar = 0x10000 + ((u32::from(high) - 0xd800) << 10) + (u32::from(low) - 0xdc00);
    char::from_u32(scalar)
}

// Complete tool strings can validate all four digits together. The streaming
// parser retains its incremental state across chunk boundaries.
#[inline]
fn unit(bytes: &[u8]) -> Option<u16> {
    // An invalid digit sets a bit above the 16-bit result regardless of
    // its position. This permits one range check after joining the digits.
    const HEX: [u32; 256] = {
        let mut table = [0x10000; 256];
        let mut i = 0;
        while i < 10 {
            table[b'0' as usize + i] = i as u32;
            i += 1;
        }
        i = 0;
        while i < 6 {
            table[b'a' as usize + i] = 10 + i as u32;
            table[b'A' as usize + i] = 10 + i as u32;
            i += 1;
        }
        table
    };
    let [a, b, c, d, ..] = bytes else { return None };
    let [a, b, c, d] = [*a, *b, *c, *d].map(|byte| HEX[byte as usize]);
    u16::try_from(a << 12 | b << 8 | c << 4 | d).ok()
}

/// Input starts just after the first JSON Unicode escape prefix.
#[inline(always)]
pub(super) fn unicode_escape(digits: &str) -> Option<(char, &str)> {
    let high = unit(digits.as_bytes())?;
    if (0xd800..=0xdbff).contains(&high) {
        let rest = digits[4..].strip_prefix("\\u")?;
        let low = unit(rest.as_bytes())?;
        Some((pair(high, low)?, &rest[4..]))
    } else {
        Some((char::from_u32(u32::from(high))?, &digits[4..]))
    }
}

#[cfg(test)]
mod tests {
    use super::{Escape, unicode_escape, unit};

    fn incremental(digits: &str) -> Option<char> {
        let mut state = Escape::AfterSlash;
        state.advance(b'u').ok()?;
        for byte in digits.bytes() {
            if let Some(ch) = state.advance(byte).ok()? {
                return Some(ch);
            }
        }
        None
    }

    #[test]
    fn invalid_bytes_fail_in_every_hex_position() {
        for index in 0..4 {
            for byte in 0..=u8::MAX {
                let mut digits = *b"Ff09";
                digits[index] = byte;
                assert_eq!(unit(&digits).is_some(), byte.is_ascii_hexdigit());
            }
        }
    }

    #[test]
    fn every_utf16_unit_agrees_with_streaming() {
        for unit in 0..=u16::MAX {
            let digits = format!("{unit:04X}끝");
            let expected = char::from_u32(u32::from(unit));
            assert_eq!(unicode_escape(&digits), expected.map(|ch| (ch, "끝")));
            assert_eq!(incremental(&digits), expected);
        }
    }

    #[test]
    fn paired_and_invalid_escapes_agree_with_streaming() {
        for high in 0xd800..=0xdbff {
            for low in [0xdbff, 0xdc00, 0xdc01, 0xdfff, 0xe000] {
                let digits = format!("{high:04x}\\u{low:04X}x");
                assert_eq!(
                    unicode_escape(&digits),
                    incremental(&digits).map(|ch| (ch, "x"))
                );
            }
        }
        for invalid in [
            "",
            "123",
            "x000",
            "0G00",
            "00:0",
            "000/",
            "0🙂",
            "D800\\u0🙂",
            "D800\\uD800",
        ] {
            assert!(unicode_escape(invalid).is_none());
        }
    }
}
