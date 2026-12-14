//! Decode GOOSE frames produced by an independent implementation:
//! libiec61850 v1.6.2 GoosePublisher (source: tests/fixtures/goose_publisher_source.c),
//! captured with tshark on Linux loopback. Expected values are the values
//! the publisher program set, not values read back from this decoder.

use scout_core::goose::monitor::{Event, Monitor};
use scout_core::goose::{parse_goose_frame, MmsData};
use scout_core::pcap::{PcapReader, LINKTYPE_ETHERNET};

const CAPTURE: &[u8] = include_bytes!("fixtures/goose_libiec61850_v1.6.2.pcap");

#[test]
fn decodes_libiec61850_publisher_frames() {
    let r = PcapReader::new(CAPTURE).unwrap();
    assert_eq!(r.linktype, LINKTYPE_ETHERNET);
    let msgs: Vec<_> = r.map(|p| { let p = p.unwrap(); (p.ts_us, parse_goose_frame(p.data).unwrap()) }).collect();
    assert_eq!(msgs.len(), 8, "two publisher runs x 4 frames");

    let (_, m) = &msgs[0];
    assert_eq!(m.dst.0, [0x01, 0x0C, 0xCD, 0x01, 0x00, 0x01]);
    assert_eq!(m.header.appid, 0x1001);
    let vlan = m.vlan.expect("libiec61850 always tags frames");
    assert_eq!((vlan.priority, vlan.vid), (4, 0));
    assert_eq!(msgs[4].1.vlan.unwrap().vid, 5);

    let p = &m.pdu;
    assert_eq!(p.gocb_ref, "SIMPLEIOGenericIO/LLN0$GO$gcbAnalogValues");
    assert_eq!(p.dat_set, "SIMPLEIOGenericIO/LLN0$AnalogValues");
    assert_eq!(p.go_id.as_deref(), Some("goid1"));
    assert_eq!(p.time_allowed_to_live_ms, 500);
    assert_eq!(p.conf_rev, 1);
    assert!(p.simulation);
    assert!(!p.nds_com);
    assert_eq!(p.num_dat_set_entries, 9);
    assert_eq!((p.st_num, p.sq_num), (1, 0));

    let d = &p.all_data;
    assert_eq!(d.len(), 9);
    assert_eq!(d[0], MmsData::Boolean(true));
    assert_eq!(d[1], MmsData::Integer(-1234));
    assert_eq!(d[2], MmsData::Unsigned(70000));
    assert_eq!(d[3], MmsData::Float(3.25));
    // Dbpos-like 2-bit string: bit0=1, bit1=0
    assert_eq!(d[4].bits().unwrap(), vec![true, false]);
    // 13-bit quality with bit 1 set
    let q = d[5].bits().unwrap();
    assert_eq!(q.len(), 13);
    assert_eq!(q.iter().filter(|b| **b).count(), 1);
    assert!(q[1]);
    match &d[6] {
        MmsData::UtcTime(t) => {
            assert_eq!(t.seconds, 1_765_716_000);
            assert_eq!(t.unix_millis(), 1_765_716_000_123);
        }
        other => panic!("expected UtcTime, got {other:?}"),
    }
    assert_eq!(d[7], MmsData::VisibleString("ABC".into()));
    assert_eq!(d[8], MmsData::Structure(vec![MmsData::Boolean(false), MmsData::Integer(7)]));
    // Only flag expected: simulation.
    assert_eq!(m.findings(), vec!["simulation/test flag set".to_string()]);
}

#[test]
fn monitor_tracks_sequence_and_state_changes() {
    let mut mon = Monitor::new();
    let mut events = Vec::new();
    for p in PcapReader::new(CAPTURE).unwrap().take(4) {
        let p = p.unwrap();
        let m = parse_goose_frame(p.data).unwrap();
        events.push(mon.observe(p.ts_us, &m).1);
    }
    assert_eq!(events[0], vec![Event::NewStream]);
    assert!(events[1].is_empty() && events[2].is_empty(), "{events:?}");
    assert_eq!(events[3], vec![Event::StateChange { from_st: 1, to_st: 2 }]);
}

#[test]
fn monitor_detects_restart_and_ttl() {
    let mut mon = Monitor::new();
    let pkts: Vec<_> = PcapReader::new(CAPTURE).unwrap().map(|p| p.unwrap()).collect();
    let mut last_ts = 0;
    let mut all = Vec::new();
    for p in &pkts {
        let m = parse_goose_frame(p.data).unwrap();
        all.extend(mon.observe(p.ts_us, &m).1);
        last_ts = p.ts_us;
    }
    // Second run of the publisher restarts at stNum 1.
    assert!(all.contains(&Event::StNumRegression { from_st: 2, to_st: 1 }), "{all:?}");
    // TTL 500 ms: nothing expired just after the last frame, expired 600 ms later.
    assert!(mon.check_ttl(last_ts + 100_000).is_empty());
    let exp = mon.check_ttl(last_ts + 600_000);
    assert_eq!(exp.len(), 1);
}

#[test]
fn truncated_frames_are_errors_not_panics() {
    let p = PcapReader::new(CAPTURE).unwrap().next().unwrap().unwrap();
    for cut in 0..p.data.len() {
        let _ = parse_goose_frame(&p.data[..cut]);
    }
}
