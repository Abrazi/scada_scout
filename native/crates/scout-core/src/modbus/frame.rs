//! ADU framing: Modbus TCP (MBAP header, Modbus Messaging on TCP/IP
//! Implementation Guide V1.0b §3.1.3) and serial RTU (Modbus over Serial
//! Line V1.02 §2.5.1).

use super::crc::crc16;
use std::time::Duration;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MbapHeader {
    pub transaction_id: u16,
    /// Always 0 for Modbus.
    pub protocol_id: u16,
    /// Number of following bytes (unit id + PDU).
    pub length: u16,
    pub unit_id: u8,
}

pub const MBAP_LEN: usize = 7;
/// Largest PDU allowed by the specification (253 bytes).
pub const MAX_PDU_LEN: usize = 253;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FrameError {
    Truncated,
    BadProtocolId(u16),
    BadLength(u16),
    BadCrc { expected: u16, got: u16 },
    PduTooLong(usize),
}

impl std::fmt::Display for FrameError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{self:?}")
    }
}
impl std::error::Error for FrameError {}

pub fn encode_tcp(transaction_id: u16, unit_id: u8, pdu: &[u8]) -> Result<Vec<u8>, FrameError> {
    if pdu.len() > MAX_PDU_LEN {
        return Err(FrameError::PduTooLong(pdu.len()));
    }
    let len = (pdu.len() + 1) as u16;
    let mut out = Vec::with_capacity(MBAP_LEN + pdu.len());
    out.extend_from_slice(&transaction_id.to_be_bytes());
    out.extend_from_slice(&0u16.to_be_bytes());
    out.extend_from_slice(&len.to_be_bytes());
    out.push(unit_id);
    out.extend_from_slice(pdu);
    Ok(out)
}

pub fn decode_mbap(buf: &[u8]) -> Result<MbapHeader, FrameError> {
    if buf.len() < MBAP_LEN {
        return Err(FrameError::Truncated);
    }
    let h = MbapHeader {
        transaction_id: u16::from_be_bytes([buf[0], buf[1]]),
        protocol_id: u16::from_be_bytes([buf[2], buf[3]]),
        length: u16::from_be_bytes([buf[4], buf[5]]),
        unit_id: buf[6],
    };
    if h.protocol_id != 0 {
        return Err(FrameError::BadProtocolId(h.protocol_id));
    }
    if h.length < 2 || h.length as usize > MAX_PDU_LEN + 1 {
        return Err(FrameError::BadLength(h.length));
    }
    Ok(h)
}

/// Decode a complete TCP ADU; returns header and PDU slice.
pub fn decode_tcp(buf: &[u8]) -> Result<(MbapHeader, &[u8]), FrameError> {
    let h = decode_mbap(buf)?;
    let end = MBAP_LEN - 1 + h.length as usize;
    if buf.len() < end {
        return Err(FrameError::Truncated);
    }
    Ok((h, &buf[MBAP_LEN..end]))
}

pub fn encode_rtu(unit_id: u8, pdu: &[u8]) -> Result<Vec<u8>, FrameError> {
    if pdu.len() > MAX_PDU_LEN {
        return Err(FrameError::PduTooLong(pdu.len()));
    }
    let mut out = Vec::with_capacity(pdu.len() + 3);
    out.push(unit_id);
    out.extend_from_slice(pdu);
    let crc = crc16(&out);
    out.extend_from_slice(&crc.to_le_bytes());
    Ok(out)
}

/// Validate an RTU frame and return (unit id, PDU).
pub fn decode_rtu(frame: &[u8]) -> Result<(u8, &[u8]), FrameError> {
    if frame.len() < 4 {
        return Err(FrameError::Truncated);
    }
    let (body, crc_bytes) = frame.split_at(frame.len() - 2);
    let got = u16::from_le_bytes([crc_bytes[0], crc_bytes[1]]);
    let expected = crc16(body);
    if got != expected {
        return Err(FrameError::BadCrc { expected, got });
    }
    Ok((body[0], &body[1..]))
}

/// RTU silent intervals (t1.5, t3.5). For baud rates above 19200 the
/// specification recommends fixed values of 750 µs and 1.750 ms
/// (Modbus over Serial Line V1.02 §2.5.1.1). Character = 11 bits
/// (start + 8 data + parity/stop + stop).
pub fn rtu_silent_intervals(baud: u32) -> (Duration, Duration) {
    if baud > 19_200 {
        return (Duration::from_micros(750), Duration::from_micros(1750));
    }
    let char_us = 11_000_000.0 / baud as f64;
    (
        Duration::from_nanos((char_us * 1.5 * 1000.0).round() as u64),
        Duration::from_nanos((char_us * 3.5 * 1000.0).round() as u64),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tcp_roundtrip() {
        let adu = encode_tcp(0x1234, 0x11, &[0x03, 0x00, 0x00, 0x00, 0x01]).unwrap();
        assert_eq!(adu, vec![0x12, 0x34, 0, 0, 0, 6, 0x11, 3, 0, 0, 0, 1]);
        let (h, pdu) = decode_tcp(&adu).unwrap();
        assert_eq!(h.transaction_id, 0x1234);
        assert_eq!(h.unit_id, 0x11);
        assert_eq!(pdu, &[0x03, 0x00, 0x00, 0x00, 0x01]);
    }

    #[test]
    fn rtu_roundtrip_and_crc_check() {
        let f = encode_rtu(1, &[0x03, 0x00, 0x00, 0x00, 0x0A]).unwrap();
        assert_eq!(f, vec![0x01, 0x03, 0x00, 0x00, 0x00, 0x0A, 0xC5, 0xCD]);
        assert_eq!(decode_rtu(&f).unwrap(), (1, &[0x03, 0x00, 0x00, 0x00, 0x0A][..]));
        let mut bad = f.clone();
        bad[3] ^= 1;
        assert!(matches!(decode_rtu(&bad), Err(FrameError::BadCrc { .. })));
    }

    #[test]
    fn silent_intervals() {
        let (_, t35) = rtu_silent_intervals(9600);
        // 11 bits / 9600 baud * 3.5 = 4.0104 ms
        assert_eq!(t35.as_micros(), 4010);
        assert_eq!(rtu_silent_intervals(115_200).1, Duration::from_micros(1750));
    }

    #[test]
    fn bad_protocol_id() {
        assert_eq!(decode_mbap(&[0, 1, 0, 1, 0, 2, 1]), Err(FrameError::BadProtocolId(1)));
    }
}
