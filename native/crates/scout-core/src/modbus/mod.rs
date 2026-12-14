//! Modbus application protocol (Modbus Application Protocol Specification
//! V1.1b3) and its TCP (MBAP) / serial RTU framings (Modbus over Serial Line
//! V1.02).

pub mod address;
pub mod codec;
pub mod crc;
pub mod frame;
pub mod pdu;
pub mod planner;

pub use address::{DataAddress, Table};
pub use codec::{DataType, Value, WordOrder};
pub use pdu::{ReadFunction, ReadRequest};
