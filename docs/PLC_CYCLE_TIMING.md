# PLC scan cycle: 10 ms at 99.99 % on Windows, feasibility

| Item | Value |
|---|---|
| Requirement (from user) | ~10 ms refresh cycle, 99.99 % timing accuracy, Windows |
| Status | PRELIMINARY: one 5-minute measurement per configuration on one PC |
| Tool | `scout cycle-bench` (native/crates/scout-core/src/timing.rs), SHA-256 `3294c220…455b` |

## 1. What "99.99 % accuracy" is taken to mean

**ASSUMPTION A1:** 99.99 % of cycles start no later than 1 ms after their scheduled time, with no skipped cycles. Taken literally, 99.99 % of 10 ms would be ±1 µs, which no general-purpose OS (and few PLCs) can meet. **Owner:** Majid, to confirm the tolerance, the measurement point (cycle start or I/O update) and what a miss costs (alarm, trip, or nothing).

At 100 cycles per second, 99.99 % allows **one late cycle every 100 s**.

## 2. Measured on PC-ENG-07 (14 Dec 2026)

Windows 11 Pro 10.0.26200, Intel Core i9-13900 (24 C / 32 T), power plan "HP Optimized", AC power, otherwise idle. 30 000 cycles (5 min) per run. FACT (measured).

| Run | Configuration | p50 | p99 | p99.99 | max | ≤ 1 ms | overruns |
|---|---|---|---|---|---|---|---|
| a | High-res waitable timer + 500 µs spin, TIME_CRITICAL + MMCSS | 0.2 µs | 269 µs | 865 µs | 1.06 ms | **99.9967 %** | 0 |
| b | as a + 2 ms CPU load per cycle, pinned to CPU 2 | 0.3 µs | 289 µs | 929 µs | **9.48 ms** | **99.9900 %** | 0 |
| c | plain sleep, normal priority, no spin (≈ today's Python loop) | 342 µs | 805 µs | 7.94 ms | 9.96 ms | 99.857 % | 0 |

For comparison, the shared cloud Linux VM used for development, running configuration c, gave 99.5 % within 1 ms.

## 3. Assessment

1. **Average determinism is achievable on stock Windows with the right timer technique.** Run a met the target. Run c, which is effectively what the Python runtime does, missed it about 14× over (0.14 % late against 0.01 % allowed). The timer method decides the result; the language does not. CALCULATION from §2.
2. **It is not guaranteed.** Run b hit exactly 99.99 % and still had one 9.5 ms excursion. Windows gives no upper bound on interrupt/DPC latency from drivers (NIC, GPU, storage, USB, antivirus). 30 000 samples cannot prove a 10⁻⁴ tail: 3 misses is the whole budget. A claim needs **≥ 1 000 000 cycles (~2.8 h)** under the real load (UI open, comms polling, antivirus scanning). ENGINEERING JUDGEMENT.
3. **The Python runtime cannot hold this.** The ST interpreter runs under the GIL, shared with the Qt UI and protocol threads, and garbage collection pauses all of them. The PR's fix (monotonic clock, absolute deadlines, `time.sleep`) helps, but the scan itself must move out of Python. INFERENCE.
4. **The cycle is not the I/O.** A 10 ms scan reading Modbus/MMS devices over Ethernet gets data no fresher than the device response time, typically several ms to tens of ms per transaction for field devices. I/O must run asynchronously into a process image that the cycle snapshots. A "10 ms cycle" must not be read as "10 ms I/O update". ENGINEERING JUDGEMENT.

## 4. C or Rust

Run-time performance is equivalent: both compile to native code with no GC. **Recommendation: Rust.**
- The cycle timer and Windows timer code already exist and are tested (`timing.rs`).
- Memory safety matters in a loop that also handles network data.
- Compiling ST to C would need a C compiler (MSVC/TCC) installed on every target PC. A Rust bytecode VM ships inside one exe.

Per-scan compute for typical ST programs is microseconds either way. Scheduling is what limits timing, not compute.

## 5. Recommended path

| Level | What | Expected outcome |
|---|---|---|
| Soft-RT (P5) | Rust runtime: ST → bytecode, dedicated thread with waitable timer + spin, MMCSS/TIME_CRITICAL, pinned core, no allocation in the hot loop, async I/O into a process image; Python UI only configures and monitors via shared memory | Meets A1 on a tuned PC with high probability; verify with a ≥ 1 M-cycle soak |
| PC tuning | High Performance power plan, BIOS C-state/SpeedStep review, LatencyMon to find DPC offenders, exclude the runtime from real-time AV scanning | Reduces the tail (the 9.5 ms excursion) |
| Hard-RT | Windows RT extension (e.g. IntervalZero RTX64, Kithara, acontis) **or** a separate target: Linux PREEMPT_RT (in mainline since 6.12) on an IPC, or a real PLC | Bounded worst case; needed if a late cycle has a safety or protection consequence |

**If a late or missed cycle could cause an unsafe state, a Windows soft-RT runtime is not acceptable for that function.** It belongs in a PLC or a certified safety controller (IEC 61508/61511 lifecycle), with SCADA Scout as the supervisory and test tool.

## 6. Outstanding

| Ref | Item | Owner |
|---|---|---|
| A1 | Confirm the tolerance definition and the consequence of a miss | Majid |
| T1 | 1 M-cycle soak with the UI and comms running, after the P5 runtime exists | Claude/Majid |
| T2 | LatencyMon trace on PC-ENG-07 to identify the source of the 9.5 ms excursion | Majid |
