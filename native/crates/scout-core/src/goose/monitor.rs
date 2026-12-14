//! Passive GOOSE stream supervision.
//!
//! Tracks every publisher stream (source MAC, APPID, gocbRef) and reports
//! state changes, lost/duplicated/out-of-order retransmissions, publisher
//! restarts, configuration-revision changes and timeAllowedtoLive expiry.
//!
//! Semantics follow IEC 61850-7-2 / 8-1 GOOSE behaviour: a data change
//! increments `stNum` and restarts `sqNum`; retransmissions keep `stNum` and
//! increment `sqNum`; a subscriber treats the stream as lost if no message
//! arrives within `timeAllowedtoLive` of the previous one.
//! Whether `sqNum` restarts at 0 or 1 differs between implementations and
//! editions, so the monitor accepts both after a state change.

use super::{GooseMessage, Mac};
use std::collections::BTreeMap;

#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct StreamKey {
    pub src: Mac,
    pub appid: u16,
    pub gocb_ref: String,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Event {
    NewStream,
    StateChange { from_st: u64, to_st: u64 },
    SequenceGap { st_num: u64, expected_sq: u64, got_sq: u64 },
    Duplicate { st_num: u64, sq_num: u64 },
    OutOfOrder { st_num: u64, last_sq: u64, got_sq: u64 },
    /// stNum went backwards: publisher restart or a second publisher using the same identity.
    StNumRegression { from_st: u64, to_st: u64 },
    /// stNum skipped one or more state changes (frames lost during a burst).
    StateChangesMissed { from_st: u64, to_st: u64 },
    ConfRevChanged { from: u64, to: u64 },
    DataSetSizeChanged { from: usize, to: usize },
    TtlExpired { silent_for_us: u64, ttl_ms: u64 },
    Recovered { silent_for_us: u64 },
}

#[derive(Debug, Clone)]
pub struct StreamState {
    pub last_rx_us: u64,
    pub st_num: u64,
    pub sq_num: u64,
    pub conf_rev: u64,
    pub ttl_ms: u64,
    pub entries: usize,
    pub frames: u64,
    pub state_changes: u64,
    pub gaps: u64,
    pub expired: bool,
}

#[derive(Default)]
pub struct Monitor {
    streams: BTreeMap<StreamKey, StreamState>,
}

impl Monitor {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn streams(&self) -> impl Iterator<Item = (&StreamKey, &StreamState)> {
        self.streams.iter()
    }

    pub fn observe(&mut self, rx_us: u64, msg: &GooseMessage) -> (StreamKey, Vec<Event>) {
        let key = StreamKey { src: msg.src, appid: msg.header.appid, gocb_ref: msg.pdu.gocb_ref.clone() };
        let p = &msg.pdu;
        let mut ev = Vec::new();
        match self.streams.get_mut(&key) {
            None => {
                ev.push(Event::NewStream);
                self.streams.insert(
                    key.clone(),
                    StreamState {
                        last_rx_us: rx_us,
                        st_num: p.st_num,
                        sq_num: p.sq_num,
                        conf_rev: p.conf_rev,
                        ttl_ms: p.time_allowed_to_live_ms,
                        entries: p.all_data.len(),
                        frames: 1,
                        state_changes: 0,
                        gaps: 0,
                        expired: false,
                    },
                );
            }
            Some(s) => {
                if s.expired {
                    ev.push(Event::Recovered { silent_for_us: rx_us.saturating_sub(s.last_rx_us) });
                    s.expired = false;
                }
                if p.conf_rev != s.conf_rev {
                    ev.push(Event::ConfRevChanged { from: s.conf_rev, to: p.conf_rev });
                }
                if p.all_data.len() != s.entries {
                    ev.push(Event::DataSetSizeChanged { from: s.entries, to: p.all_data.len() });
                }
                if p.st_num > s.st_num {
                    ev.push(Event::StateChange { from_st: s.st_num, to_st: p.st_num });
                    if p.st_num > s.st_num + 1 {
                        ev.push(Event::StateChangesMissed { from_st: s.st_num, to_st: p.st_num });
                    }
                    if p.sq_num > 1 {
                        ev.push(Event::SequenceGap { st_num: p.st_num, expected_sq: 0, got_sq: p.sq_num });
                        s.gaps += 1;
                    }
                    s.state_changes += 1;
                } else if p.st_num < s.st_num {
                    ev.push(Event::StNumRegression { from_st: s.st_num, to_st: p.st_num });
                } else {
                    let expected = s.sq_num.wrapping_add(1);
                    let wrapped = s.sq_num == u32::MAX as u64 && p.sq_num <= 1;
                    if p.sq_num == s.sq_num {
                        ev.push(Event::Duplicate { st_num: p.st_num, sq_num: p.sq_num });
                    } else if p.sq_num < s.sq_num && !wrapped {
                        ev.push(Event::OutOfOrder { st_num: p.st_num, last_sq: s.sq_num, got_sq: p.sq_num });
                    } else if p.sq_num > expected {
                        ev.push(Event::SequenceGap { st_num: p.st_num, expected_sq: expected, got_sq: p.sq_num });
                        s.gaps += 1;
                    }
                }
                s.last_rx_us = rx_us;
                s.st_num = p.st_num;
                s.sq_num = p.sq_num;
                s.conf_rev = p.conf_rev;
                s.ttl_ms = p.time_allowed_to_live_ms;
                s.entries = p.all_data.len();
                s.frames += 1;
            }
        }
        (key, ev)
    }

    /// Report streams whose last message is older than its timeAllowedtoLive.
    pub fn check_ttl(&mut self, now_us: u64) -> Vec<(StreamKey, Event)> {
        let mut out = Vec::new();
        for (k, s) in self.streams.iter_mut() {
            let silent = now_us.saturating_sub(s.last_rx_us);
            if !s.expired && silent > s.ttl_ms * 1000 {
                s.expired = true;
                out.push((k.clone(), Event::TtlExpired { silent_for_us: silent, ttl_ms: s.ttl_ms }));
            }
        }
        out
    }
}
