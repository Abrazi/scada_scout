//! Minimal ASN.1 BER TLV reader (definite lengths only, as used by
//! IEC 61850-8-1 GOOSE/SV encodings).

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Class {
    Universal,
    Application,
    Context,
    Private,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Tag {
    pub class: Class,
    pub constructed: bool,
    pub number: u32,
}

impl Tag {
    pub const fn context(number: u32, constructed: bool) -> Self {
        Tag { class: Class::Context, constructed, number }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BerError {
    Truncated(&'static str),
    IndefiniteLength,
    LengthTooLarge,
    Unexpected(String),
}

impl std::fmt::Display for BerError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{self:?}")
    }
}
impl std::error::Error for BerError {}

#[derive(Debug, Clone, Copy)]
pub struct Tlv<'a> {
    pub tag: Tag,
    pub value: &'a [u8],
}

pub struct Reader<'a> {
    buf: &'a [u8],
    pos: usize,
}

impl<'a> Reader<'a> {
    pub fn new(buf: &'a [u8]) -> Self {
        Self { buf, pos: 0 }
    }

    pub fn is_empty(&self) -> bool {
        self.pos >= self.buf.len()
    }

    fn byte(&mut self, what: &'static str) -> Result<u8, BerError> {
        let b = *self.buf.get(self.pos).ok_or(BerError::Truncated(what))?;
        self.pos += 1;
        Ok(b)
    }

    pub fn next_tlv(&mut self) -> Result<Tlv<'a>, BerError> {
        let first = self.byte("tag")?;
        let class = match first >> 6 {
            0 => Class::Universal,
            1 => Class::Application,
            2 => Class::Context,
            _ => Class::Private,
        };
        let constructed = first & 0x20 != 0;
        let mut number = (first & 0x1F) as u32;
        if number == 0x1F {
            number = 0;
            loop {
                let b = self.byte("high tag number")?;
                if number > (u32::MAX >> 7) {
                    return Err(BerError::LengthTooLarge);
                }
                number = (number << 7) | (b & 0x7F) as u32;
                if b & 0x80 == 0 {
                    break;
                }
            }
        }
        let l0 = self.byte("length")?;
        let len = if l0 < 0x80 {
            l0 as usize
        } else if l0 == 0x80 {
            return Err(BerError::IndefiniteLength);
        } else {
            let n = (l0 & 0x7F) as usize;
            if n > 4 {
                return Err(BerError::LengthTooLarge);
            }
            let mut l = 0usize;
            for _ in 0..n {
                l = (l << 8) | self.byte("long length")? as usize;
            }
            l
        };
        let end = self.pos.checked_add(len).ok_or(BerError::LengthTooLarge)?;
        if end > self.buf.len() {
            return Err(BerError::Truncated("value"));
        }
        let value = &self.buf[self.pos..end];
        self.pos = end;
        Ok(Tlv { tag: Tag { class, constructed, number }, value })
    }
}

/// Two's complement big-endian INTEGER (up to 8 octets).
pub fn decode_i64(v: &[u8]) -> Result<i64, BerError> {
    if v.is_empty() || v.len() > 8 {
        return Err(BerError::Unexpected(format!("INTEGER of {} octets", v.len())));
    }
    let mut x: i64 = if v[0] & 0x80 != 0 { -1 } else { 0 };
    for &b in v {
        x = (x << 8) | b as i64;
    }
    Ok(x)
}

/// Non-negative INTEGER (allows the leading 0x00 octet, up to 9 octets).
pub fn decode_u64(v: &[u8]) -> Result<u64, BerError> {
    let v = if v.len() > 1 && v[0] == 0 { &v[1..] } else { v };
    if v.is_empty() || v.len() > 8 {
        return Err(BerError::Unexpected(format!("unsigned of {} octets", v.len())));
    }
    Ok(v.iter().fold(0u64, |a, &b| (a << 8) | b as u64))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn long_form_length() {
        let mut data = vec![0x61, 0x81, 0x03, 0x80, 0x01, 0x41];
        let mut r = Reader::new(&data);
        let t = r.next_tlv().unwrap();
        assert_eq!(t.tag.class, Class::Application);
        assert!(t.tag.constructed);
        assert_eq!(t.tag.number, 1);
        assert_eq!(t.value.len(), 3);
        data.truncate(4);
        assert!(Reader::new(&data).next_tlv().is_err());
    }

    #[test]
    fn integers() {
        assert_eq!(decode_i64(&[0xFB, 0x2E]).unwrap(), -1234);
        assert_eq!(decode_i64(&[0x7F]).unwrap(), 127);
        assert_eq!(decode_u64(&[0x00, 0x80]).unwrap(), 128);
        assert_eq!(decode_u64(&[0x01, 0x11, 0x70]).unwrap(), 70000);
    }
}
