# SCADA Scout native core (Rust)

`scout-core` is a dependency-free Rust library (it uses `windows-sys` on Windows only). `scout` is its command-line front end. Design rationale and roadmap: [`docs/AUDIT_AND_REDESIGN.md`](../docs/AUDIT_AND_REDESIGN.md).

```
cd native
cargo test            # unit tests + GOOSE reference-capture tests
cargo build --release # -> target/release/scout(.exe)
```

## Safety model

- **Read-only.** Only Modbus FC01-04 and FC43/MEI14 exist in the crate; no write function code can be built.
- **Rate-limited.** Every active command has a minimum spacing between requests (`--rate`, default 5-10/s) and keeps a single outstanding request.
- **Bounded.** Target ranges are capped (`--max-hosts`, default 256). Unit 0 (serial broadcast) is never probed.
- Run active commands only on networks you are authorised to test, and within the site's permit-to-work.

## Commands

| Command | Purpose |
|---|---|
| `scout goose capture.pcap` | Decode GOOSE (IEC 61850-8-1), list streams, flag stNum/sqNum gaps, restarts, confRev changes, TTL expiry, simulation/ndsCom |
| `scout ports 10.0.0.0/24` | TCP connect check of OT ports (102, 502, 2404, 4840, 20000, 44818, …). No payload is sent |
| `scout modbus-units 10.0.0.5 --units 1-247` | Find responding unit ids behind a gateway, with FC43 vendor/product/revision |
| `scout modbus-read 10.0.0.5 --unit 1 --ref 400001 --type f32 --order CDAB` | Read and decode one value |
| `scout modbus-decode --regs 0x42F6,0xE979 --type f32` | Show a value under all four word orders (to identify an unknown device's convention) |
| `scout cycle-bench --period-ms 10 --cycles 60000` | Measure this PC's cyclic wake-up jitter for a PLC scan loop |

## Conventions (explicit, never implied)

- **Addressing.** `--ref` takes a Modicon reference (`40001` or `400001`), which is 1-based. The PDU address on the wire is 0-based, so `400001` is holding-register PDU 0. Some vendors publish 0-based numbers with a 4x prefix; confirm against the device register map.
- **Word order.** Byte positions of the big-endian value `ABCD` as they appear on the wire: `ABCD`, `CDAB` (word swap), `BADC` (byte swap), `DCBA` (little-endian). For 64-bit values, word swap reverses all four words. Strings are never word-reordered.
- **GOOSE.** Decodes the service PDU only. What each `allData` element means comes from the SCL data set.

## Building for Windows from Linux

```
rustup target add x86_64-pc-windows-gnu
apt install gcc-mingw-w64-x86-64
CARGO_TARGET_X86_64_PC_WINDOWS_GNU_LINKER=x86_64-w64-mingw32-gcc cargo build --release --target x86_64-pc-windows-gnu
```
