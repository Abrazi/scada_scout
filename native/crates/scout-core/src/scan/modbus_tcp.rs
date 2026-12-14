//! Read-only Modbus/TCP client and unit-ID prober.
//!
//! Only [`ReadRequest`] (FC01-04) and [`DeviceIdRequest`] (FC43/MEI14) can be
//! sent: there is no API in this module that accepts arbitrary PDUs.
//!
//! Unit-ID notes (Modbus Messaging on TCP/IP Implementation Guide V1.0b §4.4.2):
//! for a device reached directly over TCP the unit identifier is normally
//! ignored or must be 0xFF; behind a TCP/serial gateway it selects the
//! serial slave (1-247). Unit 0 is the serial broadcast address and is
//! **never** probed by default because a gateway may forward it as a
//! broadcast to every slave on the line.

use super::RateLimiter;
use crate::modbus::frame::{decode_mbap, encode_tcp, MBAP_LEN};
use crate::modbus::pdu::{DeviceIdRequest, DeviceIdentification, PduError, ReadData, ReadRequest};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::time::{Duration, Instant};

#[derive(Debug)]
pub enum ClientError {
    Io(std::io::Error),
    Timeout,
    Pdu(PduError),
    Protocol(String),
}

impl std::fmt::Display for ClientError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ClientError::Io(e) => write!(f, "I/O: {e}"),
            ClientError::Timeout => write!(f, "response timeout"),
            ClientError::Pdu(e) => write!(f, "{e}"),
            ClientError::Protocol(s) => write!(f, "protocol: {s}"),
        }
    }
}
impl std::error::Error for ClientError {}

impl From<std::io::Error> for ClientError {
    fn from(e: std::io::Error) -> Self {
        match e.kind() {
            std::io::ErrorKind::TimedOut | std::io::ErrorKind::WouldBlock => ClientError::Timeout,
            _ => ClientError::Io(e),
        }
    }
}

pub struct ReadOnlyClient {
    stream: TcpStream,
    next_tid: u16,
    limiter: RateLimiter,
    pub last_rtt: Option<Duration>,
}

impl ReadOnlyClient {
    pub fn connect(addr: SocketAddr, timeout: Duration, limiter: RateLimiter) -> Result<Self, ClientError> {
        let stream = TcpStream::connect_timeout(&addr, timeout)?;
        stream.set_read_timeout(Some(timeout))?;
        stream.set_write_timeout(Some(timeout))?;
        stream.set_nodelay(true)?;
        Ok(Self { stream, next_tid: 1, limiter, last_rtt: None })
    }

    fn transact(&mut self, unit: u8, pdu: &[u8]) -> Result<Vec<u8>, ClientError> {
        self.limiter.wait();
        let tid = self.next_tid;
        self.next_tid = self.next_tid.wrapping_add(1).max(1);
        let adu = encode_tcp(tid, unit, pdu).map_err(|e| ClientError::Protocol(e.to_string()))?;
        let t0 = Instant::now();
        self.stream.write_all(&adu)?;
        loop {
            let mut hdr = [0u8; MBAP_LEN];
            self.stream.read_exact(&mut hdr)?;
            let h = decode_mbap(&hdr).map_err(|e| ClientError::Protocol(e.to_string()))?;
            let mut body = vec![0u8; h.length as usize - 1];
            self.stream.read_exact(&mut body)?;
            if h.transaction_id != tid {
                // Late answer to an earlier, timed-out request: discard and keep waiting.
                continue;
            }
            if h.unit_id != unit {
                return Err(ClientError::Protocol(format!("unit id echo {} != {}", h.unit_id, unit)));
            }
            self.last_rtt = Some(t0.elapsed());
            return Ok(body);
        }
    }

    pub fn read(&mut self, unit: u8, req: &ReadRequest) -> Result<ReadData, ClientError> {
        let resp = self.transact(unit, &req.encode())?;
        req.parse_response(&resp).map_err(ClientError::Pdu)
    }

    pub fn device_id(&mut self, unit: u8, req: &DeviceIdRequest) -> Result<DeviceIdentification, ClientError> {
        let resp = self.transact(unit, &req.encode())?;
        req.parse_response(&resp).map_err(ClientError::Pdu)
    }
}

#[derive(Debug)]
pub enum UnitOutcome {
    /// The device answered the read normally.
    Data(ReadData),
    /// The device answered with a Modbus exception: the unit exists (or a
    /// gateway answered on its behalf; codes 0x0A/0x0B are gateway errors).
    Exception(u8),
    Timeout,
    Error(String),
}

#[derive(Debug)]
pub struct UnitResult {
    pub unit: u8,
    pub outcome: UnitOutcome,
    pub identity: Option<DeviceIdentification>,
    pub rtt: Option<Duration>,
}

impl UnitResult {
    /// Heuristic: something answered for this unit id with a non-gateway response.
    pub fn present(&self) -> bool {
        match self.outcome {
            UnitOutcome::Data(_) => true,
            UnitOutcome::Exception(c) => c != 0x0A && c != 0x0B,
            _ => false,
        }
    }
}

#[derive(Debug, Clone)]
pub struct ProbeConfig {
    pub units: Vec<u8>,
    pub probe: ReadRequest,
    pub read_identity: bool,
    pub timeout: Duration,
    pub rate_per_s: f64,
}

impl ProbeConfig {
    pub fn default_units() -> Vec<u8> {
        let mut v: Vec<u8> = (1..=247).collect();
        v.push(255);
        v
    }
}

/// Sweep unit ids on one TCP endpoint. Reconnects after I/O errors so one
/// silent unit behind a gateway does not poison the rest of the sweep.
pub fn probe_units(
    addr: SocketAddr,
    cfg: &ProbeConfig,
    mut on_result: impl FnMut(&UnitResult),
) -> Result<Vec<UnitResult>, ClientError> {
    if cfg.units.contains(&0) {
        return Err(ClientError::Protocol(
            "unit 0 is the serial broadcast address and is not probed".into(),
        ));
    }
    let mut client = ReadOnlyClient::connect(addr, cfg.timeout, RateLimiter::per_second(cfg.rate_per_s))?;
    let mut out = Vec::new();
    for &unit in &cfg.units {
        let (outcome, rtt) = match client.read(unit, &cfg.probe) {
            Ok(d) => (UnitOutcome::Data(d), client.last_rtt),
            Err(ClientError::Pdu(PduError::Exception { code, .. })) => (UnitOutcome::Exception(code.0), client.last_rtt),
            Err(ClientError::Timeout) => (UnitOutcome::Timeout, None),
            Err(e) => {
                let msg = e.to_string();
                client = ReadOnlyClient::connect(addr, cfg.timeout, RateLimiter::per_second(cfg.rate_per_s))?;
                (UnitOutcome::Error(msg), None)
            }
        };
        let mut r = UnitResult { unit, outcome, identity: None, rtt };
        if cfg.read_identity && r.present() {
            r.identity = client.device_id(unit, &DeviceIdRequest::basic()).ok();
        }
        on_result(&r);
        out.push(r);
    }
    Ok(out)
}
