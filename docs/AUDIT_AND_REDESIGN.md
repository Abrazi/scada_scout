# SCADA Scout: protocol audit and redesign plan

| Item | Value |
|---|---|
| Scope | Protocol engines (IEC 61850 MMS/GOOSE/SCL, Modbus TCP/RTU, IEC 60870-5-104, OPC UA), discovery, PLC runtime timing |
| Baseline audited | branch `new` @ `6603f7a` |
| Status | PRELIMINARY: engineering review, not a certification or conformance test |
| Method | Code reading, running the existing test suite, building libiec61850 v1.6.2 from source and pymodbus 3.9.2 / 3.16.3 as independent references, tshark 4.x |

Evidence classes used below: **FACT** (verified by running code or reading the cited source), **INFERENCE** (engineering reading of the code, not exercised), **RECOMMENDATION**.

## 1. Summary

SCADA Scout is a substantial Python/Qt tool (~74 k lines under `src/`) with good breadth: an IEC 61850 MMS client and server built on libiec61850 via ctypes, SBO control with ctlNum and originator handling, SCD/ICD parsing, Modbus TCP and RTU master and slave, packet capture, an OPC UA bridge, and an ST/SFC PLC runtime.

As a *scouting/discovery* tool it has these gaps:

1. There is no network discovery. Nothing finds devices: every device must be typed in by hand.
2. GOOSE is only read as control-block attributes over MMS. Live GOOSE traffic is never decoded or supervised.
3. IEC 61850 data is polled, not reported. Report control blocks are listed but never enabled.
4. The IEC 104 "client" generates random numbers, and before this PR the factory for it imported a module that does not exist.
5. Modbus issues one request per signal and broke silently on pymodbus < 3.10.
6. Several defaults could block, or mislead, work on real IEDs.

## 2. Findings

Severity: CRITICAL = wrong data or an unsafe action on live equipment is plausible; MAJOR = a feature does not work or is unreliable in normal field conditions; MINOR = correctness or quality issue with limited impact; OBSERVATION.

| # | Sev | Area | Finding | Evidence | Status in this PR |
|---|---|---|---|---|---|
| F1 | CRITICAL | IEC 104 | `IEC104Client` opens no connection and returns random values, but it is offered in the UI as "IEC 60870-5-104 RTU". Random data could be taken for field data. | FACT: `src/protocols/iec104/client.py` | **Fixed (interim):** the device tree, every signal and the log are labelled SIMULATED. A real client is planned for P4. |
| F2 | MAJOR | IEC 104 | The device factory imports `src.protocols.iec104.mock_client`, which does not exist, so adding an IEC 104 device raises `ImportError`. | FACT: `device_manager_core.py:669` | **Fixed** |
| F3 | CRITICAL | IEC 61850 | `write_signal` wrote every non-control attribute with **FC=CF**, whatever the attribute's real FC. Setpoints (SP), setting groups (SE) and substitution (SV) were addressed in the wrong namespace. Online discovery also never stored the FC on the `Signal`. | FACT: `adapter.py` `write_signal`, Signal construction in `_discover_online` | **Fixed:** the FC now comes from the signal. A missing or non-writable FC (ST/MX/…) is refused. Discovery now records the FC. |
| F4 | MAJOR | IEC 61850 | A generic write to `…Oper…` called `operate()` directly, bypassing `send_command`'s ctlModel/SBO logic. | FACT | **Fixed:** it now goes through `send_command`. |
| F5 | MAJOR | IEC 61850 | `connect()` aborted if ICMP ping failed. Substation firewalls often drop ICMP while allowing TCP 102. On Linux, `ping -W 1000` meant 1000 *seconds* per reply. | FACT | **Fixed:** ping failure is now a warning, and the per-OS timeout units are corrected. |
| F6 | MAJOR | IEC 61850 | No report (BRCB/URCB) subscription; everything is polled. Polling misses transients, loses the IED timestamp/quality/reason-for-inclusion semantics and loads the IED. | FACT: no `installReportHandler`/`setRCBValues` use outside generated bindings | Planned P3 |
| F7 | MAJOR | GOOSE | No GOOSE decoder or subscriber: only GoCB attributes over MMS and a capture filter string. stNum/sqNum/TTL supervision, simulation flag and confRev mismatches are invisible. | FACT | **Native decoder + stream monitor added** (offline pcap). Live capture is P2. |
| F8 | MAJOR | Modbus | Hard-coded `device_id=` keyword; pymodbus ≤ 3.9 uses `slave=`. `requirements.txt` allows `>=3.5.0`, so on those versions every Modbus call raised `TypeError`. | FACT: verified against the 3.9.2 and 3.16.3 wheels | **Fixed:** `compat.unit_kw()` adapts to the installed signature. Tested with real pymodbus 3.9.2. |
| F9 | MAJOR | Modbus | One request per signal (no block reads). With N signals there are N round trips per poll, which loads devices and serial links badly. | FACT: `read_signal` | Planner implemented natively; wiring into the adapter is P2 |
| F10 | MAJOR | Discovery | No network or unit-ID discovery and no device identification (FC43/14, MMS Identify). | FACT | **Native read-only, rate-limited port check, unit-ID probe and FC43 identification added** |
| F11 | MAJOR | PLC | The scan loop uses `time.time()` (wall clock), relative sleeps (drift) and `Event.wait` (timer-tick quantisation on Windows). There is no jitter or overrun measurement. | FACT (code); INFERENCE (Windows quantisation) | **Improved:** monotonic clock, absolute deadlines, overrun and jitter counters. See `PLC_CYCLE_TIMING.md` for the 10 ms feasibility assessment. |
| F12 | MAJOR | Safety | No global write policy. Writes and controls to live devices are available everywhere (UI, scripts, PLC runtime) with no read-only mode. | INFERENCE | Decided: no change (see §4) |
| F13 | MINOR | Modbus | The `ModbusEndianness` label "Little-endian (CDAB)" is misleading: CDAB is word-swapped big-endian. True little-endian is DCBA. Strings were also word-reversed under word-swap orders. | FACT: `register_mapping.py` | Native codec defines this explicitly; Python labels in P2 |
| F14 | MINOR | Modbus | Address convention: the UI uses 0-based PDU addresses with no Modicon (4xxxx) translation shown, which is the usual off-by-one source. | INFERENCE | Native `DataAddress` provides explicit 5/6-digit Modicon ↔ PDU conversion |
| F15 | MINOR | IEC 61850 | Online discovery only browses FC ST/MX/CO/SP/CF/DC, so SG/SE/SV/BL/EX attributes are not listed. | FACT: `_discover_online` | P3 |
| F16 | MINOR | SCL | `xml.etree` parsing of untrusted SCD files gives no protection against entity-expansion attacks. | INFERENCE | Use `defusedxml` (P3) |
| F17 | MINOR | OPC UA | Uses `opcua` (python-opcua), which upstream has deprecated in favour of `asyncua`. | NOT VERIFIED here; check upstream README | P4 |
| F18 | MINOR | Tests/CI | Several tests call `sys.exit()` at import or need Windows DLLs and fixture files that are not in the repo. 6 tests fail even with libiec61850 1.6.2 loaded. CI runs only on `main`/`develop` and uses deprecated `upload-artifact@v3`. | FACT | New native CI added; legacy test clean-up is P2 |
| F19 | OBSERVATION | Repo | Windows DLLs (`iec61850.dll`, `wpcap.dll`, MSVC runtimes), large captures and many one-off scripts and notes are committed at the root. Provenance and licence of `wpcap.dll` should be recorded. | FACT | P2 housekeeping |
| F20 | OBSERVATION | Scripting | User scripts run in-process via `exec` with full access to device writes. This is by design, but it sits outside any write policy. | FACT | Covered by F12 |

Measured test baseline: with libiec61850 1.6.2 loaded, 47 passed, 6 failed (all pre-existing ctlNum/originator tests) and 5 collection errors (missing fixtures/Qt). The 6 failures are unchanged by this PR. This PR adds 11 Python tests, which pass on pymodbus 3.9.2 and 3.16.3, and 38 Rust tests.

## 3. Redesign: Rust native core + Python UI

**Decision (RECOMMENDATION):** keep the Python/Qt application and libiec61850. Move protocol codecs, discovery and timing-critical loops into a dependency-free Rust crate, `native/crates/scout-core`.

Why:
- **libiec61850 stays.** It is a mature, widely deployed MMS/ACSE/ISO stack. Re-implementing MMS in Rust would be years of conformance work for no field benefit.
- **Rust for codecs, scanners and cyclic loops.** It is memory-safe for parsing untrusted network input (GOOSE/SV frames, Modbus responses), deterministic (no GC), and produces a single static `.exe`. C would be as fast, but parsing hostile input in C is where CVEs come from.
- **Read-only by construction.** The native Modbus module has no write request type at all. The scanner cannot emit FC5/6/15/16/22/23.

| Phase | Content | Status |
|---|---|---|
| P1 | `scout-core`: Modbus PDU/MBAP/RTU+CRC, Modicon addressing, codec (ABCD/CDAB/BADC/DCBA), block planner, read-only TCP client + unit-ID probe + FC43; GOOSE decoder + stream monitor; pcap reader; OT port check; cycle timer + jitter stats. `scout` CLI. Python fixes F2-F5, F8, F11 | **This PR** |
| P2 | PyO3 module `scout_native` (in-process). Modbus adapter uses planner + native codec. Live GOOSE/SV capture (Npcap/libpcap) feeding the event log. SV 9-2LE decoder. Fix legacy tests | Next |
| P3 | IEC 61850 reporting (BRCB/URCB enable, GI, entryID/overflow), MMS Identify + server directory scouting, **configured-vs-actual diff** (SCD/CID vs online model; GOOSE publications vs SCD subscriptions), defusedxml | |
| P4 | Native IEC 60870-5-104 client (APCI U/S/I, k/w, t1-t3, GI, read-only by default), DNP3 evaluation (licensing to be checked), OPC UA on asyncua | |
| P5 | PLC runtime: ST → bytecode, Rust VM in a dedicated cyclic thread with a process image; RT target options per `PLC_CYCLE_TIMING.md` | |

Rules carried into all phases: explicit Modbus addressing and word order on every point; IEC 61850 data model (SCL/LN/DO/DA/FC) kept separate from services (MMS read/write/control, reporting, GOOSE, SV); every active feature is rate-limited, bounded and read-only unless the user deliberately enables writes.

## 4. Decision record

**F12 write policy.** Option proposed: a global live-device write policy (READ_ONLY / CONFIRM / ALLOW). **Decision (Majid, 2026-12-14): no change.** Writes and controls remain available in the UI, scripts and PLC runtime as today. Only the new native scanner and probe tools are read-only, which they are by construction. The residual risk is an accidental write or control to a live device; it is mitigated by the IEC 61850 control path honouring the IED's ctlModel (F4) and by the FC checks on writes (F3).

## 5. Verification performed

- **GOOSE:** frames generated by libiec61850 v1.6.2 `GoosePublisher` (source in `native/crates/scout-core/tests/fixtures/`), captured with tshark, and decoded by `scout-core`. Every field and all 9 dataset values (boolean, int32, uint32, float32, 2-bit and 13-bit bit-strings, UtcTime, VisibleString, structure) match the values the publisher set. stNum change and publisher restart are detected. Wireshark 4.x's own GOOSE dissector asserted (`recursion_depth`) on these frames, so it was not usable as the second reference.
- **Modbus:** `scout` CLI against a pymodbus 3.9.2 server: unit-ID probe, FC43 identity, FLOAT32 ABCD/CDAB and BCD16 reads all decode correctly. CRC-16 matches the pymodbus `FramerRTU` CRC and the CRC-16/MODBUS check value. Observed: pymodbus 3.9.2 answers an unknown unit with the non-standard exception function code `0x80` (handled).
- **Windows:** `scout.exe` cross-compiled (x86_64-pc-windows-gnu) and run on the target PC for the cycle benchmark.
