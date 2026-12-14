//! TCP connect check for well-known industrial service ports.
//!
//! A full TCP handshake followed by an immediate close; no application data
//! is sent. Some legacy embedded stacks handle half-open or rapid connection
//! churn poorly, so this is rate-limited and sequential.
//!
//! An open port is evidence of a listener only; the service identity must be
//! confirmed with a protocol-level probe (e.g. Modbus FC43, MMS Identify).

use super::RateLimiter;
use std::net::{IpAddr, SocketAddr, TcpStream};
use std::time::{Duration, Instant};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct KnownPort {
    pub port: u16,
    pub service: &'static str,
}

/// IANA-registered / de-facto ports. Port 102 (ISO-TSAP, RFC 1006) is shared
/// by IEC 61850 MMS and Siemens S7comm; it does not identify the protocol.
pub const OT_PORTS: &[KnownPort] = &[
    KnownPort { port: 102, service: "ISO-TSAP (IEC 61850 MMS / S7comm)" },
    KnownPort { port: 502, service: "Modbus/TCP" },
    KnownPort { port: 2404, service: "IEC 60870-5-104" },
    KnownPort { port: 4840, service: "OPC UA" },
    KnownPort { port: 20000, service: "DNP3" },
    KnownPort { port: 44818, service: "EtherNet/IP (explicit)" },
    KnownPort { port: 1911, service: "Niagara Fox" },
    KnownPort { port: 789, service: "Red Lion Crimson" },
    KnownPort { port: 9600, service: "OMRON FINS" },
    KnownPort { port: 18245, service: "GE SRTP" },
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PortState {
    Open { connect_time: Duration },
    Closed,
    Filtered,
    Error(String),
}

#[derive(Debug, Clone)]
pub struct PortResult {
    pub addr: SocketAddr,
    pub state: PortState,
}

/// Note: on Windows a refused connection is only reported after the stack's
/// SYN retries (about 2 s even on loopback). With a shorter `timeout` a closed
/// port is reported as `Filtered`, so `Filtered` means "no answer within the
/// timeout", not proof of a firewall.
pub fn check(addr: SocketAddr, timeout: Duration) -> PortState {
    let t0 = Instant::now();
    match TcpStream::connect_timeout(&addr, timeout) {
        Ok(s) => {
            let _ = s.shutdown(std::net::Shutdown::Both);
            PortState::Open { connect_time: t0.elapsed() }
        }
        Err(e) => match e.kind() {
            std::io::ErrorKind::ConnectionRefused => PortState::Closed,
            std::io::ErrorKind::TimedOut | std::io::ErrorKind::WouldBlock => PortState::Filtered,
            _ => PortState::Error(e.to_string()),
        },
    }
}

pub fn sweep(
    hosts: &[IpAddr],
    ports: &[u16],
    timeout: Duration,
    limiter: &mut RateLimiter,
    mut on_result: impl FnMut(&PortResult),
) -> Vec<PortResult> {
    let mut out = Vec::new();
    for &h in hosts {
        for &p in ports {
            limiter.wait();
            let r = PortResult { addr: SocketAddr::new(h, p), state: check(SocketAddr::new(h, p), timeout) };
            on_result(&r);
            out.push(r);
        }
    }
    out
}

pub fn service_name(port: u16) -> &'static str {
    OT_PORTS.iter().find(|k| k.port == port).map_or("unknown", |k| k.service)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn open_and_closed() {
        let l = TcpListener::bind("127.0.0.1:0").unwrap();
        let open = l.local_addr().unwrap();
        assert!(matches!(check(open, Duration::from_secs(1)), PortState::Open { .. }));
        drop(l);
        // Port just released: expect refused on loopback. Windows retransmits
        // the SYN after an RST (~2 s on loopback) before reporting
        // WSAECONNREFUSED, so the timeout must exceed that.
        assert_eq!(check(open, Duration::from_secs(5)), PortState::Closed);
    }
}
