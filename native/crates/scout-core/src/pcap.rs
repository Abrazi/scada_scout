//! Classic libpcap file reader (not pcapng). Enough for offline analysis of
//! captures exported from Wireshark ("Save As... pcap") or tcpdump.

use std::fmt;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PcapError(pub String);

impl fmt::Display for PcapError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for PcapError {}

pub const LINKTYPE_ETHERNET: u32 = 1;

#[derive(Debug, Clone, Copy)]
pub struct Packet<'a> {
    /// Timestamp in microseconds since the Unix epoch.
    pub ts_us: u64,
    pub orig_len: u32,
    pub data: &'a [u8],
}

pub struct PcapReader<'a> {
    buf: &'a [u8],
    pos: usize,
    big_endian: bool,
    nanos: bool,
    pub linktype: u32,
}

impl<'a> PcapReader<'a> {
    pub fn new(buf: &'a [u8]) -> Result<Self, PcapError> {
        if buf.len() < 24 {
            return Err(PcapError("file shorter than pcap global header".into()));
        }
        let magic = u32::from_le_bytes(buf[0..4].try_into().unwrap());
        let (big_endian, nanos) = match magic {
            0xA1B2_C3D4 => (false, false),
            0xA1B2_3C4D => (false, true),
            0xD4C3_B2A1 => (true, false),
            0x4D3C_B2A1 => (true, true),
            0x0A0D_0D0A => {
                return Err(PcapError(
                    "pcapng is not supported; save the capture as classic pcap (editcap -F pcap)".into(),
                ))
            }
            m => return Err(PcapError(format!("not a pcap file (magic 0x{m:08X})"))),
        };
        let mut r = Self { buf, pos: 24, big_endian, nanos, linktype: 0 };
        r.linktype = r.u32_at(20);
        Ok(r)
    }

    fn u32_at(&self, at: usize) -> u32 {
        let b: [u8; 4] = self.buf[at..at + 4].try_into().unwrap();
        if self.big_endian {
            u32::from_be_bytes(b)
        } else {
            u32::from_le_bytes(b)
        }
    }
}

impl<'a> Iterator for PcapReader<'a> {
    type Item = Result<Packet<'a>, PcapError>;

    fn next(&mut self) -> Option<Self::Item> {
        if self.pos >= self.buf.len() {
            return None;
        }
        if self.pos + 16 > self.buf.len() {
            self.pos = self.buf.len();
            return Some(Err(PcapError("truncated record header".into())));
        }
        let sec = self.u32_at(self.pos) as u64;
        let frac = self.u32_at(self.pos + 4) as u64;
        let incl = self.u32_at(self.pos + 8) as usize;
        let orig_len = self.u32_at(self.pos + 12);
        let start = self.pos + 16;
        if start + incl > self.buf.len() {
            self.pos = self.buf.len();
            return Some(Err(PcapError("truncated packet data".into())));
        }
        self.pos = start + incl;
        let ts_us = sec * 1_000_000 + if self.nanos { frac / 1000 } else { frac };
        Some(Ok(Packet { ts_us, orig_len, data: &self.buf[start..start + incl] }))
    }
}
