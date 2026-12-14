//! Register value codec with explicit byte/word order.
//!
//! Modbus itself only defines 16-bit big-endian registers. Multi-register
//! values are vendor conventions. The four orders below are named by the
//! position of the bytes of the big-endian value `A B C D` (`A` = MSB) as
//! they appear on the wire, register by register:
//!
//! | Order  | regs on wire (32-bit) | common name                          |
//! |--------|-----------------------|--------------------------------------|
//! | `ABCD` | `[AB][CD]`            | big-endian, high word first          |
//! | `CDAB` | `[CD][AB]`            | word-swapped (low word first)        |
//! | `BADC` | `[BA][DC]`            | byte-swapped within words            |
//! | `DCBA` | `[DC][BA]`            | fully little-endian                  |
//!
//! For 64-bit values "word swap" reverses **all four** words (`GH EF CD AB`),
//! i.e. the low word is transmitted first. Some devices instead swap only
//! word pairs; that convention is not assumed and must be verified against
//! the device register map.
//!
//! Strings: ASCII, two characters per register, first character in the high
//! byte by default. Only the byte-swap flag applies to strings; registers are
//! never reordered.

use std::fmt;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum WordOrder {
    ABCD,
    CDAB,
    BADC,
    DCBA,
}

impl WordOrder {
    pub fn word_swap(self) -> bool {
        matches!(self, WordOrder::CDAB | WordOrder::DCBA)
    }
    pub fn byte_swap(self) -> bool {
        matches!(self, WordOrder::BADC | WordOrder::DCBA)
    }
    pub fn parse(s: &str) -> Option<Self> {
        match s.trim().to_ascii_uppercase().as_str() {
            "ABCD" | "BIG" | "BE" => Some(Self::ABCD),
            "CDAB" | "WORDSWAP" => Some(Self::CDAB),
            "BADC" | "BYTESWAP" => Some(Self::BADC),
            "DCBA" | "LITTLE" | "LE" => Some(Self::DCBA),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum DataType {
    U16,
    I16,
    U32,
    I32,
    F32,
    U64,
    I64,
    F64,
    /// 4 packed BCD digits in one register.
    Bcd16,
    /// 8 packed BCD digits in two registers (word order applies).
    Bcd32,
    /// ASCII string spanning `n` registers.
    Ascii(u16),
}

impl DataType {
    pub fn register_count(self) -> u16 {
        match self {
            DataType::U16 | DataType::I16 | DataType::Bcd16 => 1,
            DataType::U32 | DataType::I32 | DataType::F32 | DataType::Bcd32 => 2,
            DataType::U64 | DataType::I64 | DataType::F64 => 4,
            DataType::Ascii(n) => n,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum Value {
    U64(u64),
    I64(i64),
    F64(f64),
    Text(String),
}

impl Value {
    pub fn as_f64(&self) -> Option<f64> {
        match *self {
            Value::U64(v) => Some(v as f64),
            Value::I64(v) => Some(v as f64),
            Value::F64(v) => Some(v),
            Value::Text(_) => None,
        }
    }
}

impl fmt::Display for Value {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Value::U64(v) => write!(f, "{v}"),
            Value::I64(v) => write!(f, "{v}"),
            Value::F64(v) => write!(f, "{v}"),
            Value::Text(s) => write!(f, "{s:?}"),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CodecError {
    WrongRegisterCount { expected: usize, got: usize },
    InvalidBcd(u64),
    NotAscii,
    OutOfRange(String),
}

impl fmt::Display for CodecError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{self:?}")
    }
}
impl std::error::Error for CodecError {}

/// Re-order wire registers into canonical big-endian bytes.
fn to_be_bytes(regs: &[u16], order: WordOrder) -> Vec<u8> {
    let mut words: Vec<u16> = regs.to_vec();
    if order.word_swap() {
        words.reverse();
    }
    let mut out = Vec::with_capacity(words.len() * 2);
    for w in words {
        let w = if order.byte_swap() { w.swap_bytes() } else { w };
        out.extend_from_slice(&w.to_be_bytes());
    }
    out
}

/// Inverse of [`to_be_bytes`].
fn from_be_bytes(bytes: &[u8], order: WordOrder) -> Vec<u16> {
    let mut words: Vec<u16> = bytes
        .chunks_exact(2)
        .map(|c| {
            let w = u16::from_be_bytes([c[0], c[1]]);
            if order.byte_swap() {
                w.swap_bytes()
            } else {
                w
            }
        })
        .collect();
    if order.word_swap() {
        words.reverse();
    }
    words
}

fn bcd_to_u64(v: u64, digits: u32) -> Result<u64, CodecError> {
    let mut out = 0u64;
    for i in (0..digits).rev() {
        let nib = (v >> (i * 4)) & 0xF;
        if nib > 9 {
            return Err(CodecError::InvalidBcd(v));
        }
        out = out * 10 + nib;
    }
    Ok(out)
}

pub fn decode(regs: &[u16], dtype: DataType, order: WordOrder) -> Result<Value, CodecError> {
    let n = dtype.register_count() as usize;
    if regs.len() != n {
        return Err(CodecError::WrongRegisterCount { expected: n, got: regs.len() });
    }
    if let DataType::Ascii(_) = dtype {
        let mut bytes = Vec::with_capacity(n * 2);
        for &w in regs {
            let w = if order.byte_swap() { w.swap_bytes() } else { w };
            bytes.extend_from_slice(&w.to_be_bytes());
        }
        while bytes.last() == Some(&0) {
            bytes.pop();
        }
        if !bytes.is_ascii() {
            return Err(CodecError::NotAscii);
        }
        return Ok(Value::Text(String::from_utf8(bytes).expect("ascii")));
    }
    let b = to_be_bytes(regs, order);
    Ok(match dtype {
        DataType::U16 => Value::U64(u16::from_be_bytes([b[0], b[1]]) as u64),
        DataType::I16 => Value::I64(i16::from_be_bytes([b[0], b[1]]) as i64),
        DataType::U32 => Value::U64(u32::from_be_bytes(b[..4].try_into().unwrap()) as u64),
        DataType::I32 => Value::I64(i32::from_be_bytes(b[..4].try_into().unwrap()) as i64),
        DataType::F32 => Value::F64(f32::from_be_bytes(b[..4].try_into().unwrap()) as f64),
        DataType::U64 => Value::U64(u64::from_be_bytes(b[..8].try_into().unwrap())),
        DataType::I64 => Value::I64(i64::from_be_bytes(b[..8].try_into().unwrap())),
        DataType::F64 => Value::F64(f64::from_be_bytes(b[..8].try_into().unwrap())),
        DataType::Bcd16 => Value::U64(bcd_to_u64(u16::from_be_bytes([b[0], b[1]]) as u64, 4)?),
        DataType::Bcd32 => {
            Value::U64(bcd_to_u64(u32::from_be_bytes(b[..4].try_into().unwrap()) as u64, 8)?)
        }
        DataType::Ascii(_) => unreachable!(),
    })
}

/// Encode a value into wire registers. Used by simulators and tests only;
/// the scanner never writes to devices.
pub fn encode(value: &Value, dtype: DataType, order: WordOrder) -> Result<Vec<u16>, CodecError> {
    let oor = || CodecError::OutOfRange(format!("{value} does not fit {dtype:?}"));
    let int = || -> Result<i128, CodecError> {
        match *value {
            Value::U64(v) => Ok(v as i128),
            Value::I64(v) => Ok(v as i128),
            Value::F64(v) if v.fract() == 0.0 => Ok(v as i128),
            _ => Err(oor()),
        }
    };
    let bytes: Vec<u8> = match dtype {
        DataType::U16 => u16::try_from(int()?).map_err(|_| oor())?.to_be_bytes().to_vec(),
        DataType::I16 => i16::try_from(int()?).map_err(|_| oor())?.to_be_bytes().to_vec(),
        DataType::U32 => u32::try_from(int()?).map_err(|_| oor())?.to_be_bytes().to_vec(),
        DataType::I32 => i32::try_from(int()?).map_err(|_| oor())?.to_be_bytes().to_vec(),
        DataType::U64 => u64::try_from(int()?).map_err(|_| oor())?.to_be_bytes().to_vec(),
        DataType::I64 => i64::try_from(int()?).map_err(|_| oor())?.to_be_bytes().to_vec(),
        DataType::F32 => (value.as_f64().ok_or_else(oor)? as f32).to_be_bytes().to_vec(),
        DataType::F64 => value.as_f64().ok_or_else(oor)?.to_be_bytes().to_vec(),
        DataType::Bcd16 | DataType::Bcd32 => {
            let digits = if dtype == DataType::Bcd16 { 4 } else { 8 };
            let v = u64::try_from(int()?).map_err(|_| oor())?;
            if v >= 10u64.pow(digits) {
                return Err(oor());
            }
            let s = format!("{v:0width$}", width = digits as usize);
            let mut packed = 0u64;
            for c in s.bytes() {
                packed = (packed << 4) | (c - b'0') as u64;
            }
            if digits == 4 {
                (packed as u16).to_be_bytes().to_vec()
            } else {
                (packed as u32).to_be_bytes().to_vec()
            }
        }
        DataType::Ascii(n) => {
            let Value::Text(s) = value else { return Err(oor()) };
            if !s.is_ascii() || s.len() > n as usize * 2 {
                return Err(oor());
            }
            let mut b = s.as_bytes().to_vec();
            b.resize(n as usize * 2, 0);
            return Ok(b
                .chunks_exact(2)
                .map(|c| {
                    let w = u16::from_be_bytes([c[0], c[1]]);
                    if order.byte_swap() {
                        w.swap_bytes()
                    } else {
                        w
                    }
                })
                .collect());
        }
    };
    Ok(from_be_bytes(&bytes, order))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn float_orders() {
        // 123.456f32 = 0x42F6E979 -> A=42 B=F6 C=E9 D=79
        let cases = [
            (WordOrder::ABCD, [0x42F6, 0xE979]),
            (WordOrder::CDAB, [0xE979, 0x42F6]),
            (WordOrder::BADC, [0xF642, 0x79E9]),
            (WordOrder::DCBA, [0x79E9, 0xF642]),
        ];
        for (order, regs) in cases {
            let v = decode(&regs, DataType::F32, order).unwrap().as_f64().unwrap();
            assert!((v - 123.456).abs() < 1e-4, "{order:?}");
            assert_eq!(encode(&Value::F64(123.456), DataType::F32, order).unwrap(), regs.to_vec());
        }
    }

    #[test]
    fn u64_word_swap_reverses_all_words() {
        let v = Value::U64(0x0102_0304_0506_0708);
        assert_eq!(
            encode(&v, DataType::U64, WordOrder::CDAB).unwrap(),
            vec![0x0708, 0x0506, 0x0304, 0x0102]
        );
        assert_eq!(
            encode(&v, DataType::U64, WordOrder::DCBA).unwrap(),
            vec![0x0807, 0x0605, 0x0403, 0x0201]
        );
    }

    #[test]
    fn signed() {
        assert_eq!(decode(&[0xFFFE], DataType::I16, WordOrder::ABCD).unwrap(), Value::I64(-2));
        assert_eq!(
            decode(&[0xFFFF, 0xFFFE], DataType::I32, WordOrder::ABCD).unwrap(),
            Value::I64(-2)
        );
    }

    #[test]
    fn bcd() {
        assert_eq!(decode(&[0x1234], DataType::Bcd16, WordOrder::ABCD).unwrap(), Value::U64(1234));
        assert!(decode(&[0x12A4], DataType::Bcd16, WordOrder::ABCD).is_err());
        assert_eq!(
            encode(&Value::U64(12345678), DataType::Bcd32, WordOrder::CDAB).unwrap(),
            vec![0x5678, 0x1234]
        );
    }

    #[test]
    fn strings_keep_register_order() {
        let regs = encode(&Value::Text("ABCDE".into()), DataType::Ascii(3), WordOrder::CDAB).unwrap();
        assert_eq!(regs, vec![0x4142, 0x4344, 0x4500]);
        let regs_bs = encode(&Value::Text("ABCDE".into()), DataType::Ascii(3), WordOrder::BADC).unwrap();
        assert_eq!(regs_bs, vec![0x4241, 0x4443, 0x0045]);
        assert_eq!(
            decode(&regs_bs, DataType::Ascii(3), WordOrder::BADC).unwrap(),
            Value::Text("ABCDE".into())
        );
    }

    #[test]
    fn range_checks() {
        assert!(encode(&Value::I64(-1), DataType::U16, WordOrder::ABCD).is_err());
        assert!(encode(&Value::U64(70000), DataType::U16, WordOrder::ABCD).is_err());
        assert!(decode(&[1], DataType::U32, WordOrder::ABCD).is_err());
    }
}
