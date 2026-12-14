//! SCADA Scout protocol core.
//!
//! Design rules (see `docs/ARCHITECTURE_NATIVE_CORE.md`):
//! * **Read-only by construction.** The Modbus side of this crate has no
//!   builder for any write function code (FC5/6/15/16/22/23). Scanners and
//!   probes can only emit FC1-4 and FC43/MEI14 (Read Device Identification).
//! * **Explicit conventions.** Modbus addressing (0-based PDU vs 1-based /
//!   Modicon reference numbers) and register byte/word order are explicit
//!   types, never implied defaults hidden in strings.
//! * **IEC 61850 data model vs services are separate.** `goose` decodes the
//!   GOOSE *service* (IEC 61850-8-1 Ethernet mapping); it does not attempt to
//!   resolve the data model (that comes from SCL).
//! * No external dependencies on non-Windows targets, so the crate builds
//!   offline and is easy to audit.

pub mod goose;
pub mod modbus;
pub mod pcap;
pub mod scan;
pub mod timing;
