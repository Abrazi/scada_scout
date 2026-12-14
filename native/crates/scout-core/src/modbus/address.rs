//! Modbus addressing conventions, made explicit.
//!
//! The *PDU address* on the wire is always 0-based (0..=65535). Many vendor
//! documents instead use 1-based "reference numbers" in Modicon notation:
//!
//! | Table            | 5-digit refs  | 6-digit refs    | Read FC |
//! |------------------|---------------|-----------------|---------|
//! | Coil             | 00001-09999   | 000001-065536   | 01      |
//! | Discrete input   | 10001-19999   | 100001-165536   | 02      |
//! | Input register   | 30001-39999   | 300001-365536   | 04      |
//! | Holding register | 40001-49999   | 400001-465536   | 03      |
//!
//! Reference `40001` is PDU address `0` of the holding-register table.
//! Some vendors use 0-based register numbers *with* a 4x prefix (e.g.
//! "40000" = PDU 0). That is not detectable from the number itself; it must
//! be confirmed against the device register map (record as an assumption).

use super::pdu::ReadFunction;
use std::fmt;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum Table {
    Coil,
    DiscreteInput,
    InputRegister,
    HoldingRegister,
}

impl Table {
    pub fn read_function(self) -> ReadFunction {
        match self {
            Table::Coil => ReadFunction::Coils,
            Table::DiscreteInput => ReadFunction::DiscreteInputs,
            Table::InputRegister => ReadFunction::InputRegisters,
            Table::HoldingRegister => ReadFunction::HoldingRegisters,
        }
    }

    pub fn from_read_function(f: ReadFunction) -> Self {
        match f {
            ReadFunction::Coils => Table::Coil,
            ReadFunction::DiscreteInputs => Table::DiscreteInput,
            ReadFunction::InputRegisters => Table::InputRegister,
            ReadFunction::HoldingRegisters => Table::HoldingRegister,
        }
    }

    fn prefix_digit(self) -> u32 {
        match self {
            Table::Coil => 0,
            Table::DiscreteInput => 1,
            Table::InputRegister => 3,
            Table::HoldingRegister => 4,
        }
    }
}

/// An unambiguous data address: table + 0-based PDU address.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct DataAddress {
    pub table: Table,
    pub pdu_address: u16,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AddressError(pub String);

impl fmt::Display for AddressError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for AddressError {}

impl DataAddress {
    pub fn from_pdu(table: Table, pdu_address: u16) -> Self {
        Self { table, pdu_address }
    }

    /// 1-based register/coil number within a table (1 -> PDU 0).
    pub fn from_one_based(table: Table, number: u32) -> Result<Self, AddressError> {
        if number == 0 || number > 65_536 {
            return Err(AddressError(format!("1-based number {number} outside 1..=65536")));
        }
        Ok(Self { table, pdu_address: (number - 1) as u16 })
    }

    /// Parse a Modicon reference number, 5-digit (`40001`) or 6-digit
    /// (`400001`). Leading zeros matter for coils, so the input is text.
    pub fn parse_modicon(reference: &str) -> Result<Self, AddressError> {
        let r = reference.trim();
        if !r.chars().all(|c| c.is_ascii_digit()) {
            return Err(AddressError(format!("'{r}' is not a numeric Modicon reference")));
        }
        let (table, number) = match r.len() {
            5 | 6 => {
                let table = match &r[..1] {
                    "0" => Table::Coil,
                    "1" => Table::DiscreteInput,
                    "3" => Table::InputRegister,
                    "4" => Table::HoldingRegister,
                    p => return Err(AddressError(format!("unknown Modicon prefix '{p}' in '{r}'"))),
                };
                let n: u32 = r[1..].parse().map_err(|_| AddressError(format!("bad number '{r}'")))?;
                (table, n)
            }
            _ => {
                return Err(AddressError(format!(
                    "'{r}' must be a 5-digit (e.g. 40001) or 6-digit (e.g. 400001) reference"
                )))
            }
        };
        if r.len() == 5 && number > 9_999 {
            return Err(AddressError(format!("'{r}' out of 5-digit range")));
        }
        Self::from_one_based(table, number)
    }

    pub fn one_based(&self) -> u32 {
        self.pdu_address as u32 + 1
    }

    /// 6-digit Modicon reference (always representable).
    pub fn modicon6(&self) -> String {
        format!("{}{:05}", self.table.prefix_digit(), self.one_based())
    }

    /// 5-digit Modicon reference, if the address is within 1..=9999.
    pub fn modicon5(&self) -> Option<String> {
        (self.one_based() <= 9_999).then(|| format!("{}{:04}", self.table.prefix_digit(), self.one_based()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn modicon_parsing() {
        assert_eq!(
            DataAddress::parse_modicon("40001").unwrap(),
            DataAddress::from_pdu(Table::HoldingRegister, 0)
        );
        assert_eq!(
            DataAddress::parse_modicon("30010").unwrap(),
            DataAddress::from_pdu(Table::InputRegister, 9)
        );
        assert_eq!(
            DataAddress::parse_modicon("00001").unwrap(),
            DataAddress::from_pdu(Table::Coil, 0)
        );
        assert_eq!(
            DataAddress::parse_modicon("465536").unwrap(),
            DataAddress::from_pdu(Table::HoldingRegister, 65535)
        );
        assert!(DataAddress::parse_modicon("40000").is_err()); // reference 0 does not exist
        assert!(DataAddress::parse_modicon("465537").is_err());
        assert!(DataAddress::parse_modicon("20001").is_err());
        assert!(DataAddress::parse_modicon("4001").is_err());
    }

    #[test]
    fn formatting() {
        let a = DataAddress::from_pdu(Table::HoldingRegister, 0);
        assert_eq!(a.modicon5().as_deref(), Some("40001"));
        assert_eq!(a.modicon6(), "400001");
        let b = DataAddress::from_pdu(Table::HoldingRegister, 20_000);
        assert_eq!(b.modicon5(), None);
        assert_eq!(b.modicon6(), "420001");
    }
}
