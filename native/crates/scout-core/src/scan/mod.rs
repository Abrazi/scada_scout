//! Active discovery with OT safety rules.
//!
//! * Read-only: only FC01-04 and FC43/MEI14 can be sent (enforced by types).
//! * Rate-limited: a minimum interval between any two transmissions
//!   (default 100 ms, i.e. 10 requests/s) and one outstanding request at a time.
//! * Bounded: target ranges are capped (default 256 hosts) unless the
//!   operator raises the cap explicitly.
//!
//! Active scanning of live OT networks must only be done with the asset
//! owner's permission and within an approved work package / permit.

pub mod modbus_tcp;
pub mod ports;

use std::net::Ipv4Addr;
use std::thread;
use std::time::{Duration, Instant};

/// Enforces a minimum spacing between transmissions.
#[derive(Debug)]
pub struct RateLimiter {
    min_interval: Duration,
    last: Option<Instant>,
}

impl RateLimiter {
    pub fn new(min_interval: Duration) -> Self {
        Self { min_interval, last: None }
    }

    pub fn per_second(rate: f64) -> Self {
        let rate = rate.clamp(0.01, 1000.0);
        Self::new(Duration::from_secs_f64(1.0 / rate))
    }

    /// Block until the next transmission is allowed.
    pub fn wait(&mut self) {
        if let Some(last) = self.last {
            let next = last + self.min_interval;
            let now = Instant::now();
            if next > now {
                thread::sleep(next - now);
            }
        }
        self.last = Some(Instant::now());
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TargetError(pub String);

impl std::fmt::Display for TargetError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for TargetError {}

/// Expand `a.b.c.d`, `a.b.c.d/nn` or `a.b.c.d-e` into host addresses.
/// For prefixes shorter than /31 the network and broadcast addresses are excluded.
pub fn expand_targets(spec: &str, max_hosts: usize) -> Result<Vec<Ipv4Addr>, TargetError> {
    let spec = spec.trim();
    let hosts: Vec<Ipv4Addr> = if let Some((ip, prefix)) = spec.split_once('/') {
        let ip: Ipv4Addr = ip.parse().map_err(|_| TargetError(format!("bad IPv4 '{ip}'")))?;
        let prefix: u32 = prefix.parse().map_err(|_| TargetError(format!("bad prefix '{prefix}'")))?;
        if prefix > 32 {
            return Err(TargetError(format!("prefix /{prefix} > 32")));
        }
        let size: u64 = 1u64 << (32 - prefix);
        if size > max_hosts as u64 + 2 {
            return Err(TargetError(format!(
                "/{prefix} covers {size} addresses; cap is {max_hosts}. Narrow the range or raise the cap deliberately"
            )));
        }
        let mask = if prefix == 0 { 0 } else { u32::MAX << (32 - prefix) };
        let net = u32::from(ip) & mask;
        let (first, last) = if prefix >= 31 { (net, net + (size as u32 - 1)) } else { (net + 1, net + size as u32 - 2) };
        (first..=last).map(Ipv4Addr::from).collect()
    } else if let Some((ip, last)) = spec.split_once('-') {
        let ip: Ipv4Addr = ip.parse().map_err(|_| TargetError(format!("bad IPv4 '{ip}'")))?;
        let last: u8 = last.parse().map_err(|_| TargetError(format!("bad range end '{last}'")))?;
        let o = ip.octets();
        if last < o[3] {
            return Err(TargetError("range end below start".into()));
        }
        (o[3]..=last).map(|x| Ipv4Addr::new(o[0], o[1], o[2], x)).collect()
    } else {
        vec![spec.parse().map_err(|_| TargetError(format!("bad IPv4 '{spec}'")))?]
    };
    if hosts.len() > max_hosts {
        return Err(TargetError(format!("{} hosts exceeds cap {max_hosts}", hosts.len())));
    }
    Ok(hosts)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cidr_and_ranges() {
        let h = expand_targets("192.168.1.0/30", 256).unwrap();
        assert_eq!(h, vec![Ipv4Addr::new(192, 168, 1, 1), Ipv4Addr::new(192, 168, 1, 2)]);
        assert_eq!(expand_targets("10.0.0.5-7", 256).unwrap().len(), 3);
        assert_eq!(expand_targets("10.0.0.5", 256).unwrap().len(), 1);
        assert!(expand_targets("10.0.0.0/16", 256).is_err());
        assert_eq!(expand_targets("10.0.0.0/24", 256).unwrap().len(), 254);
    }

    #[test]
    fn rate_limiter_spacing() {
        let mut rl = RateLimiter::new(Duration::from_millis(20));
        let t0 = Instant::now();
        for _ in 0..4 {
            rl.wait();
        }
        assert!(t0.elapsed() >= Duration::from_millis(60));
    }
}
