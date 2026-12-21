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
                    if !(0xdc00..=0xdfff).contains(&unit) {
                        return Err(());
                    }
                    let scalar =
                        0x10000 + ((u32::from(high) - 0xd800) << 10) + (u32::from(unit) - 0xdc00);
                    decoded = Some(char::from_u32(scalar).ok_or(())?);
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
