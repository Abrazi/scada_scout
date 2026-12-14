//! `scout` - SCADA Scout native command-line tools.
//!
//! All network commands are read-only and rate-limited. Run active commands
//! only on networks you are authorised to test.

use scout_core::goose::monitor::Monitor;
use scout_core::goose::{parse_goose_frame, MmsData};
use scout_core::modbus::address::DataAddress;
use scout_core::modbus::codec::{decode, DataType, WordOrder};
use scout_core::modbus::pdu::{ReadData, ReadRequest};
use scout_core::pcap::PcapReader;
use scout_core::scan::modbus_tcp::{probe_units, ProbeConfig, ReadOnlyClient, UnitOutcome};
use scout_core::scan::ports::{service_name, sweep, PortState, OT_PORTS};
use scout_core::scan::{expand_targets, RateLimiter};
use scout_core::timing::{CycleConfig, CycleTimer, JitterStats};
use std::collections::HashMap;
use std::net::{IpAddr, SocketAddr, ToSocketAddrs};
use std::process::ExitCode;
use std::time::{Duration, Instant};

const USAGE: &str = "\
scout - SCADA Scout native tools (read-only)

USAGE:
  scout goose <capture.pcap>
        Decode IEC 61850 GOOSE frames offline and report stream supervision events.
  scout ports <ip|ip/nn|ip-last> [--ports 102,502,...] [--rate 10] [--timeout-ms 1000] [--max-hosts 256]
        TCP connect check of well-known OT ports (no payload sent).
  scout modbus-units <host[:port]> [--units 1-247,255] [--ref 400001] [--rate 5] [--timeout-ms 1000] [--no-id]
        Find responding Modbus unit ids with one FC01-04 read each (+ FC43/14 identity).
  scout modbus-read <host[:port]> --unit N --ref <modicon ref> [--type u16|i16|u32|i32|f32|u64|i64|f64|bcd16|bcd32|ascii:N]
                    [--order ABCD|CDAB|BADC|DCBA] [--timeout-ms 1000]
        Read and decode one value. --ref is a Modicon reference (40001 / 400001 = holding register PDU 0).
  scout modbus-decode --regs 0x42F6,0xE979 --type f32 [--order ABCD]
        Decode register words offline.
  scout cycle-bench [--period-ms 10] [--cycles 60000] [--spin-us 500] [--tolerance-us 1000]
                    [--load-us 0] [--cpu N] [--no-elevate]
        Measure cyclic wake-up jitter of this PC for a PLC scan loop.

Write function codes are not implemented anywhere in this tool.
";

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let Some(cmd) = args.first() else {
        eprint!("{USAGE}");
        return ExitCode::from(2);
    };
    let rest = &args[1..];
    let res = match cmd.as_str() {
        "goose" => cmd_goose(rest),
        "ports" => cmd_ports(rest),
        "modbus-units" => cmd_modbus_units(rest),
        "modbus-read" => cmd_modbus_read(rest),
        "modbus-decode" => cmd_modbus_decode(rest),
        "cycle-bench" => cmd_cycle_bench(rest),
        "-h" | "--help" | "help" => {
            print!("{USAGE}");
            Ok(())
        }
        other => Err(format!("unknown command '{other}'\n\n{USAGE}")),
    };
    match res {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("error: {e}");
            ExitCode::from(1)
        }
    }
}

struct Opts {
    positional: Vec<String>,
    named: HashMap<String, String>,
    flags: Vec<String>,
}

fn parse_opts(args: &[String], flag_names: &[&str]) -> Opts {
    let mut o = Opts { positional: vec![], named: HashMap::new(), flags: vec![] };
    let mut i = 0;
    while i < args.len() {
        let a = &args[i];
        if let Some(name) = a.strip_prefix("--") {
            if flag_names.contains(&name) {
                o.flags.push(name.to_string());
            } else if let Some(v) = args.get(i + 1) {
                o.named.insert(name.to_string(), v.clone());
                i += 1;
            } else {
                o.named.insert(name.to_string(), String::new());
            }
        } else {
            o.positional.push(a.clone());
        }
        i += 1;
    }
    o
}

impl Opts {
    fn num<T: std::str::FromStr>(&self, k: &str, default: T) -> Result<T, String> {
        match self.named.get(k) {
            None => Ok(default),
            Some(v) => v.parse().map_err(|_| format!("--{k}: cannot parse '{v}'")),
        }
    }
    fn flag(&self, k: &str) -> bool {
        self.flags.iter().any(|f| f == k)
    }
}

fn resolve(hostport: &str, default_port: u16) -> Result<SocketAddr, String> {
    let s = if hostport.contains(':') { hostport.to_string() } else { format!("{hostport}:{default_port}") };
    s.to_socket_addrs()
        .map_err(|e| format!("{s}: {e}"))?
        .next()
        .ok_or_else(|| format!("{s}: no address"))
}

fn parse_dtype(s: &str) -> Result<DataType, String> {
    Ok(match s.to_ascii_lowercase().as_str() {
        "u16" => DataType::U16,
        "i16" => DataType::I16,
        "u32" => DataType::U32,
        "i32" => DataType::I32,
        "f32" => DataType::F32,
        "u64" => DataType::U64,
        "i64" => DataType::I64,
        "f64" => DataType::F64,
        "bcd16" => DataType::Bcd16,
        "bcd32" => DataType::Bcd32,
        x if x.starts_with("ascii:") => DataType::Ascii(x[6..].parse().map_err(|_| "ascii:N needs a register count")?),
        x => return Err(format!("unknown type '{x}'")),
    })
}

fn parse_units(s: &str) -> Result<Vec<u8>, String> {
    let mut v = Vec::new();
    for part in s.split(',') {
        if let Some((a, b)) = part.split_once('-') {
            let a: u8 = a.trim().parse().map_err(|_| format!("bad unit '{a}'"))?;
            let b: u8 = b.trim().parse().map_err(|_| format!("bad unit '{b}'"))?;
            v.extend(a..=b);
        } else {
            v.push(part.trim().parse().map_err(|_| format!("bad unit '{part}'"))?);
        }
    }
    Ok(v)
}

fn fmt_data(d: &MmsData) -> String {
    match d {
        MmsData::Structure(v) => format!("{{{}}}", v.iter().map(fmt_data).collect::<Vec<_>>().join(", ")),
        MmsData::Array(v) => format!("[{}]", v.iter().map(fmt_data).collect::<Vec<_>>().join(", ")),
        MmsData::BitString { .. } | MmsData::BooleanArray { .. } => {
            format!("bits:{}", d.bits().unwrap().iter().map(|b| if *b { '1' } else { '0' }).collect::<String>())
        }
        MmsData::UtcTime(t) => format!("utc:{}.{:03}(q=0x{:02X})", t.seconds, t.unix_millis() % 1000, t.quality),
        MmsData::Boolean(b) => b.to_string(),
        MmsData::Integer(i) => i.to_string(),
        MmsData::Unsigned(u) => u.to_string(),
        MmsData::Float(f) => f.to_string(),
        MmsData::VisibleString(s) | MmsData::MmsString(s) => format!("{s:?}"),
        other => format!("{other:?}"),
    }
}

fn cmd_goose(args: &[String]) -> Result<(), String> {
    let o = parse_opts(args, &[]);
    let path = o.positional.first().ok_or("capture file required")?;
    let buf = std::fs::read(path).map_err(|e| format!("{path}: {e}"))?;
    let reader = PcapReader::new(&buf).map_err(|e| e.to_string())?;
    let mut mon = Monitor::new();
    let (mut n, mut goose, mut bad, mut last_ts) = (0usize, 0usize, 0usize, 0u64);
    for p in reader {
        let p = p.map_err(|e| e.to_string())?;
        n += 1;
        last_ts = p.ts_us;
        for (k, e) in mon.check_ttl(p.ts_us) {
            println!("[{:.6}] {} {} {:?}", p.ts_us as f64 / 1e6, k.src, k.gocb_ref, e);
        }
        match parse_goose_frame(p.data) {
            Ok(m) => {
                goose += 1;
                let (k, events) = mon.observe(p.ts_us, &m);
                for e in &events {
                    println!("[{:.6}] {} APPID=0x{:04X} {} {:?}", p.ts_us as f64 / 1e6, k.src, k.appid, k.gocb_ref, e);
                }
                if events.iter().any(|e| !matches!(e, scout_core::goose::monitor::Event::Duplicate { .. })) || events.is_empty() && goose == 1 {
                    let vals: Vec<String> = m.pdu.all_data.iter().map(fmt_data).collect();
                    println!(
                        "    stNum={} sqNum={} TTL={}ms confRev={} sim={} ndsCom={} data=[{}]",
                        m.pdu.st_num, m.pdu.sq_num, m.pdu.time_allowed_to_live_ms, m.pdu.conf_rev,
                        m.pdu.simulation, m.pdu.nds_com, vals.join(", ")
                    );
                    for f in m.findings() {
                        println!("    FINDING: {f}");
                    }
                }
            }
            Err(scout_core::goose::GooseError::NotGoose(_)) | Err(scout_core::goose::GooseError::NotEthernet) => {}
            Err(e) => {
                bad += 1;
                println!("[{:.6}] malformed GOOSE: {e}", p.ts_us as f64 / 1e6);
            }
        }
    }
    let _ = last_ts;
    println!("\n{n} packets, {goose} GOOSE, {bad} malformed");
    println!("{:<20} {:<8} {:<50} {:>7} {:>7} {:>6} {:>5}", "source", "APPID", "gocbRef", "frames", "stNum", "gaps", "TTLms");
    for (k, s) in mon.streams() {
        println!(
            "{:<20} 0x{:04X}  {:<50} {:>7} {:>7} {:>6} {:>5}",
            k.src.to_string(), k.appid, k.gocb_ref, s.frames, s.st_num, s.gaps, s.ttl_ms
        );
    }
    Ok(())
}

fn cmd_ports(args: &[String]) -> Result<(), String> {
    let o = parse_opts(args, &[]);
    let target = o.positional.first().ok_or("target required (ip, ip/nn or ip-last)")?;
    let max_hosts: usize = o.num("max-hosts", 256)?;
    let hosts: Vec<IpAddr> = expand_targets(target, max_hosts).map_err(|e| e.to_string())?.into_iter().map(IpAddr::V4).collect();
    let ports: Vec<u16> = match o.named.get("ports") {
        Some(p) => p.split(',').map(|x| x.trim().parse().map_err(|_| format!("bad port '{x}'"))).collect::<Result<_, _>>()?,
        None => OT_PORTS.iter().map(|k| k.port).collect(),
    };
    let rate: f64 = o.num("rate", 10.0)?;
    let timeout = Duration::from_millis(o.num("timeout-ms", 1000)?);
    eprintln!("checking {} host(s) x {} port(s) at <= {rate}/s", hosts.len(), ports.len());
    let mut rl = RateLimiter::per_second(rate);
    sweep(&hosts, &ports, timeout, &mut rl, |r| {
        if let PortState::Open { connect_time } = r.state {
            println!("{:<22} open   {:>6.1} ms  {}", r.addr, connect_time.as_secs_f64() * 1e3, service_name(r.addr.port()));
        }
    });
    Ok(())
}

fn cmd_modbus_units(args: &[String]) -> Result<(), String> {
    let o = parse_opts(args, &["no-id"]);
    let addr = resolve(o.positional.first().ok_or("host required")?, 502)?;
    let units = match o.named.get("units") {
        Some(u) => parse_units(u)?,
        None => ProbeConfig::default_units(),
    };
    let r = DataAddress::parse_modicon(o.named.get("ref").map(String::as_str).unwrap_or("400001")).map_err(|e| e.to_string())?;
    let probe = ReadRequest::new(r.table.read_function(), r.pdu_address, 1).map_err(|e| e.to_string())?;
    let cfg = ProbeConfig {
        units,
        probe,
        read_identity: !o.flag("no-id"),
        timeout: Duration::from_millis(o.num("timeout-ms", 1000)?),
        rate_per_s: o.num("rate", 5.0)?,
    };
    eprintln!("probing {} unit id(s) on {addr} with FC{:02} @PDU {}", cfg.units.len(), probe.function.code(), probe.address);
    probe_units(addr, &cfg, |u| {
        let rtt = u.rtt.map(|d| format!("{:.1} ms", d.as_secs_f64() * 1e3)).unwrap_or_default();
        let what = match &u.outcome {
            UnitOutcome::Data(_) => "responds".to_string(),
            UnitOutcome::Exception(c) => format!("exception 0x{c:02X}"),
            UnitOutcome::Timeout => return,
            UnitOutcome::Error(e) => format!("error: {e}"),
        };
        let id = u
            .identity
            .as_ref()
            .map(|i| format!(" vendor={:?} product={:?} rev={:?}", i.get_text(0).unwrap_or_default(), i.get_text(1).unwrap_or_default(), i.get_text(2).unwrap_or_default()))
            .unwrap_or_default();
        println!("unit {:>3}: {what} {rtt}{id}", u.unit);
    })
    .map_err(|e| e.to_string())?;
    Ok(())
}

fn cmd_modbus_read(args: &[String]) -> Result<(), String> {
    let o = parse_opts(args, &[]);
    let addr = resolve(o.positional.first().ok_or("host required")?, 502)?;
    let unit: u8 = o.num("unit", 1)?;
    let r = DataAddress::parse_modicon(o.named.get("ref").ok_or("--ref required")?).map_err(|e| e.to_string())?;
    let dtype = parse_dtype(o.named.get("type").map(String::as_str).unwrap_or("u16"))?;
    let order = WordOrder::parse(o.named.get("order").map(String::as_str).unwrap_or("ABCD")).ok_or("bad --order")?;
    let qty = if r.table.read_function().is_bit_access() { 1 } else { dtype.register_count() };
    let req = ReadRequest::new(r.table.read_function(), r.pdu_address, qty).map_err(|e| e.to_string())?;
    let mut c = ReadOnlyClient::connect(addr, Duration::from_millis(o.num("timeout-ms", 1000)?), RateLimiter::per_second(10.0))
        .map_err(|e| e.to_string())?;
    let data = c.read(unit, &req).map_err(|e| e.to_string())?;
    println!("ref {} = {:?} PDU {} (FC{:02}, unit {unit})", r.modicon6(), r.table, r.pdu_address, req.function.code());
    match data {
        ReadData::Bits(b) => println!("value: {}", b[0]),
        ReadData::Registers(regs) => {
            println!("raw: {}", regs.iter().map(|w| format!("0x{w:04X}")).collect::<Vec<_>>().join(" "));
            println!("{:?} {:?}: {}", dtype, order, decode(&regs, dtype, order).map_err(|e| e.to_string())?);
        }
    }
    Ok(())
}

fn cmd_modbus_decode(args: &[String]) -> Result<(), String> {
    let o = parse_opts(args, &[]);
    let regs: Vec<u16> = o
        .named
        .get("regs")
        .ok_or("--regs required")?
        .split(',')
        .map(|x| {
            let x = x.trim();
            if let Some(h) = x.strip_prefix("0x").or_else(|| x.strip_prefix("0X")) {
                u16::from_str_radix(h, 16)
            } else {
                x.parse()
            }
            .map_err(|_| format!("bad register '{x}'"))
        })
        .collect::<Result<_, _>>()?;
    let dtype = parse_dtype(o.named.get("type").map(String::as_str).unwrap_or("u16"))?;
    match o.named.get("order") {
        Some(ord) => {
            let order = WordOrder::parse(ord).ok_or("bad --order")?;
            println!("{}", decode(&regs, dtype, order).map_err(|e| e.to_string())?);
        }
        None => {
            for order in [WordOrder::ABCD, WordOrder::CDAB, WordOrder::BADC, WordOrder::DCBA] {
                let v = decode(&regs, dtype, order).map(|v| v.to_string()).unwrap_or_else(|e| format!("({e})"));
                println!("{order:?}: {v}");
            }
        }
    }
    Ok(())
}

fn cmd_cycle_bench(args: &[String]) -> Result<(), String> {
    let o = parse_opts(args, &["no-elevate"]);
    let period = Duration::from_micros((o.num::<f64>("period-ms", 10.0)? * 1000.0) as u64);
    let cycles: usize = o.num("cycles", 60_000)?;
    let tol = Duration::from_micros(o.num("tolerance-us", 1000)?);
    let load = Duration::from_micros(o.num("load-us", 0)?);
    let cpu: Option<usize> = match o.named.get("cpu") {
        Some(c) => Some(c.parse().map_err(|_| "bad --cpu")?),
        None => None,
    };
    let cfg = CycleConfig {
        period,
        spin_margin: Duration::from_micros(o.num("spin-us", 500)?),
        elevate_priority: !o.flag("no-elevate"),
        cpu,
    };
    eprintln!(
        "cycle-bench: period {:?}, {cycles} cycles (~{:.0} s), spin {:?}, load {:?}, elevate {}, cpu {:?}",
        period,
        period.as_secs_f64() * cycles as f64,
        cfg.spin_margin,
        load,
        cfg.elevate_priority,
        cpu
    );
    let mut stats = JitterStats::with_capacity(cycles);
    let mut t = CycleTimer::new(cfg);
    for _ in 0..cycles {
        let late = t.wait_next();
        stats.record(late);
        if !load.is_zero() {
            let s = Instant::now();
            while s.elapsed() < load {
                std::hint::spin_loop();
            }
        }
    }
    let s = stats.summary(tol).ok_or("no samples")?;
    println!("os            : {} {}", std::env::consts::OS, std::env::consts::ARCH);
    println!("cycles        : {}", s.cycles);
    println!("overruns      : {} (whole periods skipped)", t.overruns);
    println!("lateness mean : {:.1} us", s.mean_us);
    println!("p50/p99       : {:.1} / {:.1} us", s.p50_us, s.p99_us);
    println!("p99.9/p99.99  : {:.1} / {:.1} us", s.p999_us, s.p9999_us);
    println!("max           : {:.1} us", s.max_us);
    println!("within {:>5.0}us: {:.4} %", s.tolerance_us, s.within_tolerance * 100.0);
    Ok(())
}
