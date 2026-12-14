//! IEC 61850-8-1 GOOSE decoding (Ethernet mapping, EtherType 0x88B8).
//!
//! This is a passive decoder for captured frames. It decodes the GOOSE
//! *service* PDU; the meaning of each `allData` element (which DO/DA it is)
//! comes from the data set definition in SCL and is not inferred here.
//!
//! Frame layout: `dst(6) src(6) [0x8100 TCI(2)]* EtherType(2)
//! APPID(2) Length(2) Reserved1(2) Reserved2(2) goosePdu`, where Length
//! counts from APPID to the end of the APDU. goosePdu is
//! `[APPLICATION 1] IMPLICIT SEQUENCE` (tag 0x61) with context tags 0..11.

pub mod ber;
pub mod monitor;

use ber::{decode_i64, decode_u64, BerError, Class, Reader};
use std::fmt;

pub const ETHERTYPE_VLAN: u16 = 0x8100;
pub const ETHERTYPE_QINQ: u16 = 0x88A8;
pub const ETHERTYPE_GOOSE: u16 = 0x88B8;
pub const ETHERTYPE_GSE_MGMT: u16 = 0x88B9;
pub const ETHERTYPE_SV: u16 = 0x88BA;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct Mac(pub [u8; 6]);

impl fmt::Display for Mac {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let m = self.0;
        write!(f, "{:02X}-{:02X}-{:02X}-{:02X}-{:02X}-{:02X}", m[0], m[1], m[2], m[3], m[4], m[5])
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct VlanTag {
    pub priority: u8,
    pub dei: bool,
    pub vid: u16,
}

#[derive(Debug, Clone, PartialEq)]
pub struct EthernetFrame<'a> {
    pub dst: Mac,
    pub src: Mac,
    pub vlans: Vec<VlanTag>,
    pub ethertype: u16,
    pub payload: &'a [u8],
}

#[derive(Debug, Clone, PartialEq)]
pub enum GooseError {
    NotEthernet,
    NotGoose(u16),
    Header(String),
    Ber(BerError),
    MissingField(&'static str),
}

impl fmt::Display for GooseError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{self:?}")
    }
}
impl std::error::Error for GooseError {}

impl From<BerError> for GooseError {
    fn from(e: BerError) -> Self {
        GooseError::Ber(e)
    }
}

pub fn parse_ethernet(frame: &[u8]) -> Result<EthernetFrame<'_>, GooseError> {
    if frame.len() < 14 {
        return Err(GooseError::NotEthernet);
    }
    let dst = Mac(frame[0..6].try_into().unwrap());
    let src = Mac(frame[6..12].try_into().unwrap());
    let mut pos = 12;
    let mut vlans = Vec::new();
    loop {
        if frame.len() < pos + 2 {
            return Err(GooseError::NotEthernet);
        }
        let et = u16::from_be_bytes([frame[pos], frame[pos + 1]]);
        if (et == ETHERTYPE_VLAN || et == ETHERTYPE_QINQ) && frame.len() >= pos + 4 {
            let tci = u16::from_be_bytes([frame[pos + 2], frame[pos + 3]]);
            vlans.push(VlanTag { priority: (tci >> 13) as u8, dei: tci & 0x1000 != 0, vid: tci & 0x0FFF });
            pos += 4;
            continue;
        }
        return Ok(EthernetFrame { dst, src, vlans, ethertype: et, payload: &frame[pos + 2..] });
    }
}

/// MMS `Data` CHOICE as used in GOOSE `allData` (ISO 9506-2 / IEC 61850-8-1).
#[derive(Debug, Clone, PartialEq)]
pub enum MmsData {
    Array(Vec<MmsData>),
    Structure(Vec<MmsData>),
    Boolean(bool),
    /// Bits MSB-first in each octet; `bits()` yields them in order.
    BitString { unused_bits: u8, bytes: Vec<u8> },
    Integer(i64),
    Unsigned(u64),
    Float(f64),
    OctetString(Vec<u8>),
    VisibleString(String),
    GeneralizedTime(String),
    BinaryTime(Vec<u8>),
    Bcd(i64),
    BooleanArray { unused_bits: u8, bytes: Vec<u8> },
    MmsString(String),
    UtcTime(UtcTime),
    Unknown { tag: u32, raw: Vec<u8> },
}

impl MmsData {
    /// Bit-string bits in transmission order (bit 0 = MSB of first octet).
    pub fn bits(&self) -> Option<Vec<bool>> {
        match self {
            MmsData::BitString { unused_bits, bytes } | MmsData::BooleanArray { unused_bits, bytes } => {
                let n = bytes.len() * 8 - (*unused_bits as usize).min(bytes.len() * 8);
                Some((0..n).map(|i| bytes[i / 8] & (0x80 >> (i % 8)) != 0).collect())
            }
            _ => None,
        }
    }
}

/// IEC 61850 UtcTime: 4 octets seconds since 1970-01-01 UTC, 3 octets
/// fraction of second (value / 2^24), 1 octet TimeQuality.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct UtcTime {
    pub seconds: u32,
    pub fraction: u32,
    pub quality: u8,
}

impl UtcTime {
    pub fn from_bytes(b: &[u8]) -> Option<Self> {
        if b.len() != 8 {
            return None;
        }
        Some(UtcTime {
            seconds: u32::from_be_bytes([b[0], b[1], b[2], b[3]]),
            fraction: u32::from_be_bytes([0, b[4], b[5], b[6]]),
            quality: b[7],
        })
    }

    /// Milliseconds since the Unix epoch (rounded).
    pub fn unix_millis(&self) -> u64 {
        self.seconds as u64 * 1000 + ((self.fraction as u64 * 1000 + (1 << 23)) >> 24)
    }

    pub fn leap_second_known(&self) -> bool {
        self.quality & 0x80 != 0
    }
    pub fn clock_failure(&self) -> bool {
        self.quality & 0x40 != 0
    }
    pub fn clock_not_synchronized(&self) -> bool {
        self.quality & 0x20 != 0
    }
    /// Number of significant bits in the fraction (0-24; 31 = unspecified).
    pub fn accuracy_bits(&self) -> u8 {
        self.quality & 0x1F
    }
}

fn decode_float(v: &[u8]) -> Result<f64, BerError> {
    // First octet is the exponent width: 8 -> IEEE 754 single, 11 -> double.
    match v {
        [8, a, b, c, d] => Ok(f32::from_be_bytes([*a, *b, *c, *d]) as f64),
        [11, rest @ ..] if rest.len() == 8 => Ok(f64::from_be_bytes(rest.try_into().unwrap())),
        _ => Err(BerError::Unexpected(format!("floating-point of {} octets", v.len()))),
    }
}

fn text(v: &[u8]) -> String {
    String::from_utf8_lossy(v).into_owned()
}

pub fn decode_data(tlv: ber::Tlv<'_>) -> Result<MmsData, BerError> {
    if tlv.tag.class != Class::Context {
        return Ok(MmsData::Unknown { tag: tlv.tag.number, raw: tlv.value.to_vec() });
    }
    let v = tlv.value;
    let seq = |v: &[u8]| -> Result<Vec<MmsData>, BerError> {
        let mut r = Reader::new(v);
        let mut out = Vec::new();
        while !r.is_empty() {
            out.push(decode_data(r.next_tlv()?)?);
        }
        Ok(out)
    };
    Ok(match tlv.tag.number {
        1 => MmsData::Array(seq(v)?),
        2 => MmsData::Structure(seq(v)?),
        3 => MmsData::Boolean(v.first().copied().unwrap_or(0) != 0),
        4 => MmsData::BitString { unused_bits: v.first().copied().unwrap_or(0), bytes: v.get(1..).unwrap_or(&[]).to_vec() },
        5 => MmsData::Integer(decode_i64(v)?),
        6 => MmsData::Unsigned(decode_u64(v)?),
        7 => MmsData::Float(decode_float(v)?),
        9 => MmsData::OctetString(v.to_vec()),
        10 => MmsData::VisibleString(text(v)),
        11 => MmsData::GeneralizedTime(text(v)),
        12 => MmsData::BinaryTime(v.to_vec()),
        13 => MmsData::Bcd(decode_i64(v)?),
        14 => MmsData::BooleanArray { unused_bits: v.first().copied().unwrap_or(0), bytes: v.get(1..).unwrap_or(&[]).to_vec() },
        16 => MmsData::MmsString(text(v)),
        17 => match UtcTime::from_bytes(v) {
            Some(t) => MmsData::UtcTime(t),
            None => return Err(BerError::Unexpected("utc-time must be 8 octets".into())),
        },
        n => MmsData::Unknown { tag: n, raw: v.to_vec() },
    })
}

#[derive(Debug, Clone, PartialEq)]
pub struct GooseHeader {
    pub appid: u16,
    pub length: u16,
    pub reserved1: u16,
    pub reserved2: u16,
}

impl GooseHeader {
    /// IEC 61850-8-1 Ed.2: bit 15 of Reserved1 is the Simulation flag.
    pub fn simulation_bit(&self) -> bool {
        self.reserved1 & 0x8000 != 0
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct GoosePdu {
    pub gocb_ref: String,
    pub time_allowed_to_live_ms: u64,
    pub dat_set: String,
    pub go_id: Option<String>,
    pub t: UtcTime,
    pub st_num: u64,
    pub sq_num: u64,
    /// Field [7]: "test" (Ed.1) / "simulation" (Ed.2).
    pub simulation: bool,
    pub conf_rev: u64,
    pub nds_com: bool,
    pub num_dat_set_entries: u64,
    pub all_data: Vec<MmsData>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct GooseMessage {
    pub dst: Mac,
    pub src: Mac,
    pub vlan: Option<VlanTag>,
    pub header: GooseHeader,
    pub pdu: GoosePdu,
}

impl GooseMessage {
    /// Consistency findings that a commissioning engineer would want flagged.
    pub fn findings(&self) -> Vec<String> {
        let mut f = Vec::new();
        if self.pdu.num_dat_set_entries as usize != self.pdu.all_data.len() {
            f.push(format!(
                "numDatSetEntries={} but allData has {} elements",
                self.pdu.num_dat_set_entries,
                self.pdu.all_data.len()
            ));
        }
        if self.pdu.nds_com {
            f.push("ndsCom=TRUE (control block needs commissioning)".into());
        }
        if self.pdu.simulation || self.header.simulation_bit() {
            f.push("simulation/test flag set".into());
        }
        if self.pdu.time_allowed_to_live_ms == 0 {
            f.push("timeAllowedtoLive=0".into());
        }
        if !(0x0000..=0x3FFF).contains(&self.header.appid) {
            f.push(format!("APPID 0x{:04X} outside the GOOSE range 0x0000-0x3FFF", self.header.appid));
        }
        if self.dst.0[0] & 0x01 == 0 {
            f.push(format!("destination {} is not a multicast address", self.dst));
        }
        f
    }
}

pub fn parse_goose_frame(frame: &[u8]) -> Result<GooseMessage, GooseError> {
    let eth = parse_ethernet(frame)?;
    if eth.ethertype != ETHERTYPE_GOOSE {
        return Err(GooseError::NotGoose(eth.ethertype));
    }
    let p = eth.payload;
    if p.len() < 8 {
        return Err(GooseError::Header("payload shorter than 8-octet header".into()));
    }
    let header = GooseHeader {
        appid: u16::from_be_bytes([p[0], p[1]]),
        length: u16::from_be_bytes([p[2], p[3]]),
        reserved1: u16::from_be_bytes([p[4], p[5]]),
        reserved2: u16::from_be_bytes([p[6], p[7]]),
    };
    let len = header.length as usize;
    if len < 8 || len > p.len() {
        // Ethernet padding can make the payload longer than Length, never shorter.
        return Err(GooseError::Header(format!("Length {} vs payload {}", len, p.len())));
    }
    let apdu = &p[8..len];
    let mut r = Reader::new(apdu);
    let outer = r.next_tlv()?;
    if !(outer.tag.class == Class::Application && outer.tag.number == 1 && outer.tag.constructed) {
        return Err(GooseError::Header(format!("expected goosePdu [APPLICATION 1], got {:?}", outer.tag)));
    }
    let pdu = parse_goose_pdu(outer.value)?;
    Ok(GooseMessage { dst: eth.dst, src: eth.src, vlan: eth.vlans.first().copied(), header, pdu })
}

fn parse_goose_pdu(v: &[u8]) -> Result<GoosePdu, GooseError> {
    let mut gocb_ref = None;
    let mut ttl = None;
    let mut dat_set = None;
    let mut go_id = None;
    let mut t = None;
    let mut st_num = None;
    let mut sq_num = None;
    let mut simulation = false;
    let mut conf_rev = None;
    let mut nds_com = false;
    let mut entries = None;
    let mut all_data = None;

    let mut r = Reader::new(v);
    while !r.is_empty() {
        let tlv = r.next_tlv()?;
        if tlv.tag.class != Class::Context {
            continue;
        }
        match tlv.tag.number {
            0 => gocb_ref = Some(text(tlv.value)),
            1 => ttl = Some(decode_u64(tlv.value)?),
            2 => dat_set = Some(text(tlv.value)),
            3 => go_id = Some(text(tlv.value)),
            4 => t = UtcTime::from_bytes(tlv.value),
            5 => st_num = Some(decode_u64(tlv.value)?),
            6 => sq_num = Some(decode_u64(tlv.value)?),
            7 => simulation = tlv.value.first().copied().unwrap_or(0) != 0,
            8 => conf_rev = Some(decode_u64(tlv.value)?),
            9 => nds_com = tlv.value.first().copied().unwrap_or(0) != 0,
            10 => entries = Some(decode_u64(tlv.value)?),
            11 => {
                let mut dr = Reader::new(tlv.value);
                let mut items = Vec::new();
                while !dr.is_empty() {
                    items.push(decode_data(dr.next_tlv()?)?);
                }
                all_data = Some(items);
            }
            _ => {} // [12] security / [13] fixedOffs etc.: ignored
        }
    }
    Ok(GoosePdu {
        gocb_ref: gocb_ref.ok_or(GooseError::MissingField("gocbRef"))?,
        time_allowed_to_live_ms: ttl.ok_or(GooseError::MissingField("timeAllowedtoLive"))?,
        dat_set: dat_set.ok_or(GooseError::MissingField("datSet"))?,
        go_id,
        t: t.ok_or(GooseError::MissingField("t"))?,
        st_num: st_num.ok_or(GooseError::MissingField("stNum"))?,
        sq_num: sq_num.ok_or(GooseError::MissingField("sqNum"))?,
        simulation,
        conf_rev: conf_rev.ok_or(GooseError::MissingField("confRev"))?,
        nds_com,
        num_dat_set_entries: entries.ok_or(GooseError::MissingField("numDatSetEntries"))?,
        all_data: all_data.ok_or(GooseError::MissingField("allData"))?,
    })
}
