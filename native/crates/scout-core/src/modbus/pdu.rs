//! Modbus PDUs for the **read-only** subset used by SCADA Scout's scanner.
//!
//! References: Modbus Application Protocol Specification V1.1b3,
//! §6.1-6.4 (FC01-FC04), §6.21 (FC43 / MEI type 14), §7 (exceptions).
//!
//! There is intentionally no write request type in this module.

use std::fmt;

/// Read function codes. The only request-producing function codes this crate exposes.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum ReadFunction {
    /// FC01 Read Coils (0x references).
    Coils = 1,
    /// FC02 Read Discrete Inputs (1x references).
    DiscreteInputs = 2,
    /// FC03 Read Holding Registers (4x references).
    HoldingRegisters = 3,
    /// FC04 Read Input Registers (3x references).
    InputRegisters = 4,
}

impl ReadFunction {
    pub fn code(self) -> u8 {
        self as u8
    }

    pub fn from_code(code: u8) -> Option<Self> {
        match code {
            1 => Some(Self::Coils),
            2 => Some(Self::DiscreteInputs),
            3 => Some(Self::HoldingRegisters),
            4 => Some(Self::InputRegisters),
            _ => None,
        }
    }

    pub fn is_bit_access(self) -> bool {
        matches!(self, Self::Coils | Self::DiscreteInputs)
    }

    /// Maximum quantity per request allowed by the specification
    /// (2000 bits for FC01/02, 125 registers for FC03/04).
    pub fn max_quantity(self) -> u16 {
        if self.is_bit_access() {
            2000
        } else {
            125
        }
    }
}

/// Modbus exception codes (§7).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ExceptionCode(pub u8);

impl ExceptionCode {
    pub fn description(self) -> &'static str {
        match self.0 {
            0x01 => "Illegal Function",
            0x02 => "Illegal Data Address",
            0x03 => "Illegal Data Value",
            0x04 => "Server Device Failure",
            0x05 => "Acknowledge",
            0x06 => "Server Device Busy",
            0x08 => "Memory Parity Error",
            0x0A => "Gateway Path Unavailable",
            0x0B => "Gateway Target Device Failed to Respond",
            _ => "Unknown/Non-standard exception",
        }
    }
}

impl fmt::Display for ExceptionCode {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "0x{:02X} {}", self.0, self.description())
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PduError {
    /// Request parameters outside the limits of the specification.
    InvalidRequest(String),
    /// The device returned a Modbus exception response.
    Exception { function: u8, code: ExceptionCode },
    /// Response is malformed or does not match the request.
    Malformed(String),
}

impl fmt::Display for PduError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            PduError::InvalidRequest(s) => write!(f, "invalid request: {s}"),
            PduError::Exception { function, code } => {
                write!(f, "exception response to FC{function:02}: {code}")
            }
            PduError::Malformed(s) => write!(f, "malformed response: {s}"),
        }
    }
}

impl std::error::Error for PduError {}

/// A validated read request. `address` is the **0-based PDU address** that
/// goes on the wire (see [`crate::modbus::address`] for 1-based conversions).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct ReadRequest {
    pub function: ReadFunction,
    pub address: u16,
    pub quantity: u16,
}

impl ReadRequest {
    pub fn new(function: ReadFunction, address: u16, quantity: u16) -> Result<Self, PduError> {
        if quantity == 0 || quantity > function.max_quantity() {
            return Err(PduError::InvalidRequest(format!(
                "quantity {quantity} outside 1..={} for FC{:02}",
                function.max_quantity(),
                function.code()
            )));
        }
        if address as u32 + quantity as u32 > 0x1_0000 {
            return Err(PduError::InvalidRequest(format!(
                "address {address} + quantity {quantity} exceeds the 65536-entry table"
            )));
        }
        Ok(Self { function, address, quantity })
    }

    /// Encode the request PDU (function code + data).
    pub fn encode(&self) -> Vec<u8> {
        let a = self.address.to_be_bytes();
        let q = self.quantity.to_be_bytes();
        vec![self.function.code(), a[0], a[1], q[0], q[1]]
    }

    /// Expected response PDU length for a normal (non-exception) response.
    pub fn expected_response_len(&self) -> usize {
        2 + self.response_byte_count()
    }

    fn response_byte_count(&self) -> usize {
        if self.function.is_bit_access() {
            (self.quantity as usize).div_ceil(8)
        } else {
            self.quantity as usize * 2
        }
    }

    /// Parse a response PDU for this request.
    pub fn parse_response(&self, pdu: &[u8]) -> Result<ReadData, PduError> {
        check_exception(self.function.code(), pdu)?;
        if pdu.len() < 2 {
            return Err(PduError::Malformed("response shorter than 2 bytes".into()));
        }
        if pdu[0] != self.function.code() {
            return Err(PduError::Malformed(format!(
                "function code mismatch: sent {:02}, got {:02}",
                self.function.code(),
                pdu[0]
            )));
        }
        let byte_count = pdu[1] as usize;
        let expected = self.response_byte_count();
        if byte_count != expected {
            return Err(PduError::Malformed(format!(
                "byte count {byte_count} but request for {} items needs {expected}",
                self.quantity
            )));
        }
        if pdu.len() != 2 + byte_count {
            return Err(PduError::Malformed(format!(
                "PDU length {} does not match byte count {byte_count}",
                pdu.len()
            )));
        }
        let data = &pdu[2..];
        if self.function.is_bit_access() {
            // Bits are packed LSB-first: bit 0 of byte 0 is the first requested item.
            let bits = (0..self.quantity as usize)
                .map(|i| data[i / 8] & (1 << (i % 8)) != 0)
                .collect();
            Ok(ReadData::Bits(bits))
        } else {
            let regs = data
                .chunks_exact(2)
                .map(|c| u16::from_be_bytes([c[0], c[1]]))
                .collect();
            Ok(ReadData::Registers(regs))
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ReadData {
    Bits(Vec<bool>),
    Registers(Vec<u16>),
}

fn check_exception(function: u8, pdu: &[u8]) -> Result<(), PduError> {
    if let Some(&fc) = pdu.first() {
        // Normally the echoed function code with bit 7 set. Some servers
        // (e.g. pymodbus 3.9 for an unknown unit id) answer with 0x80 + code;
        // any high-bit function code is still an exception response.
        if fc & 0x80 != 0 {
            let code = pdu.get(1).copied().ok_or_else(|| {
                PduError::Malformed("exception response without exception code".into())
            })?;
            return Err(PduError::Exception { function, code: ExceptionCode(code) });
        }
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// FC43 / MEI 14: Read Device Identification (§6.21)
// ---------------------------------------------------------------------------

/// ReadDevId access code.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DeviceIdCode {
    /// 01: basic stream (objects 0x00-0x02, mandatory).
    Basic = 1,
    /// 02: regular stream (objects 0x00-0x06 and up to 0x7F).
    Regular = 2,
    /// 03: extended stream (0x80-0xFF, private).
    Extended = 3,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DeviceIdRequest {
    pub code: DeviceIdCode,
    pub object_id: u8,
}

impl DeviceIdRequest {
    pub const FUNCTION: u8 = 0x2B;
    pub const MEI_TYPE: u8 = 0x0E;

    pub fn basic() -> Self {
        Self { code: DeviceIdCode::Basic, object_id: 0 }
    }

    pub fn encode(&self) -> Vec<u8> {
        vec![Self::FUNCTION, Self::MEI_TYPE, self.code as u8, self.object_id]
    }

    pub fn parse_response(&self, pdu: &[u8]) -> Result<DeviceIdentification, PduError> {
        check_exception(Self::FUNCTION, pdu)?;
        if pdu.len() < 7 || pdu[0] != Self::FUNCTION || pdu[1] != Self::MEI_TYPE {
            return Err(PduError::Malformed("not a FC43/MEI14 response".into()));
        }
        let conformity_level = pdu[3];
        let more_follows = pdu[4] == 0xFF;
        let next_object_id = pdu[5];
        let count = pdu[6] as usize;
        let mut objects = Vec::with_capacity(count);
        let mut i = 7;
        for _ in 0..count {
            if i + 2 > pdu.len() {
                return Err(PduError::Malformed("object header truncated".into()));
            }
            let id = pdu[i];
            let len = pdu[i + 1] as usize;
            i += 2;
            if i + len > pdu.len() {
                return Err(PduError::Malformed(format!("object 0x{id:02X} truncated")));
            }
            objects.push((id, pdu[i..i + len].to_vec()));
            i += len;
        }
        Ok(DeviceIdentification { conformity_level, more_follows, next_object_id, objects })
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DeviceIdentification {
    pub conformity_level: u8,
    pub more_follows: bool,
    pub next_object_id: u8,
    /// (object id, raw value). Values are ASCII per spec for 0x00-0x06.
    pub objects: Vec<(u8, Vec<u8>)>,
}

impl DeviceIdentification {
    pub fn object_name(id: u8) -> &'static str {
        match id {
            0x00 => "VendorName",
            0x01 => "ProductCode",
            0x02 => "MajorMinorRevision",
            0x03 => "VendorUrl",
            0x04 => "ProductName",
            0x05 => "ModelName",
            0x06 => "UserApplicationName",
            0x07..=0x7F => "Reserved/Regular",
            _ => "Private/Extended",
        }
    }

    pub fn get_text(&self, id: u8) -> Option<String> {
        self.objects
            .iter()
            .find(|(i, _)| *i == id)
            .map(|(_, v)| String::from_utf8_lossy(v).into_owned())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encode_fc03() {
        let r = ReadRequest::new(ReadFunction::HoldingRegisters, 0x006B, 3).unwrap();
        // Spec §6.3 example: 03 00 6B 00 03
        assert_eq!(r.encode(), vec![0x03, 0x00, 0x6B, 0x00, 0x03]);
    }

    #[test]
    fn parse_fc03_spec_example() {
        let r = ReadRequest::new(ReadFunction::HoldingRegisters, 0x006B, 3).unwrap();
        // Spec §6.3 example response: 03 06 02 2B 00 00 00 64
        let d = r.parse_response(&[0x03, 0x06, 0x02, 0x2B, 0x00, 0x00, 0x00, 0x64]).unwrap();
        assert_eq!(d, ReadData::Registers(vec![0x022B, 0x0000, 0x0064]));
    }

    #[test]
    fn parse_fc01_spec_example() {
        // Spec §6.1 example: read coils 20-38 (19 coils), response 01 03 CD 6B 05
        let r = ReadRequest::new(ReadFunction::Coils, 0x0013, 0x0013).unwrap();
        let d = r.parse_response(&[0x01, 0x03, 0xCD, 0x6B, 0x05]).unwrap();
        let ReadData::Bits(bits) = d else { panic!() };
        assert_eq!(bits.len(), 19);
        // 0xCD = 1100 1101 -> coils 27..20 ; LSB is coil 20
        assert_eq!(&bits[0..8], &[true, false, true, true, false, false, true, true]);
        // 0x05 -> coils 36..38 = 1,0,1
        assert_eq!(&bits[16..19], &[true, false, true]);
    }

    #[test]
    fn exception_is_reported() {
        let r = ReadRequest::new(ReadFunction::HoldingRegisters, 0, 1).unwrap();
        let e = r.parse_response(&[0x83, 0x02]).unwrap_err();
        assert_eq!(e, PduError::Exception { function: 3, code: ExceptionCode(2) });
        // Non-echoing exception (observed from pymodbus 3.9.2 for unknown unit ids)
        let e = r.parse_response(&[0x80, 0x0B]).unwrap_err();
        assert_eq!(e, PduError::Exception { function: 3, code: ExceptionCode(0x0B) });
    }

    #[test]
    fn limits_enforced() {
        assert!(ReadRequest::new(ReadFunction::HoldingRegisters, 0, 126).is_err());
        assert!(ReadRequest::new(ReadFunction::Coils, 0, 2001).is_err());
        assert!(ReadRequest::new(ReadFunction::HoldingRegisters, 0, 0).is_err());
        assert!(ReadRequest::new(ReadFunction::HoldingRegisters, 65535, 2).is_err());
        assert!(ReadRequest::new(ReadFunction::HoldingRegisters, 65535, 1).is_ok());
    }

    #[test]
    fn byte_count_mismatch_rejected() {
        let r = ReadRequest::new(ReadFunction::HoldingRegisters, 0, 2).unwrap();
        assert!(r.parse_response(&[0x03, 0x02, 0x00, 0x01]).is_err());
    }

    #[test]
    fn device_id_parse() {
        let req = DeviceIdRequest::basic();
        assert_eq!(req.encode(), vec![0x2B, 0x0E, 0x01, 0x00]);
        // Spec §6.21 style response with 3 objects.
        let mut pdu = vec![0x2B, 0x0E, 0x01, 0x01, 0x00, 0x00, 0x03];
        for (id, s) in [(0u8, "Company"), (1, "PRD-1"), (2, "V2.11")] {
            pdu.push(id);
            pdu.push(s.len() as u8);
            pdu.extend_from_slice(s.as_bytes());
        }
        let id = req.parse_response(&pdu).unwrap();
        assert_eq!(id.get_text(0).as_deref(), Some("Company"));
        assert_eq!(id.get_text(2).as_deref(), Some("V2.11"));
        assert!(!id.more_follows);
    }
}
