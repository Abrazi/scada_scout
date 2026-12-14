//! CRC-16/MODBUS: reflected polynomial 0xA001 (0x8005), initial value 0xFFFF.
//! Transmitted low byte first (Modbus over Serial Line V1.02, §2.5.1.2 / §6.2.2).

pub fn crc16(data: &[u8]) -> u16 {
    let mut crc: u16 = 0xFFFF;
    for &b in data {
        crc ^= b as u16;
        for _ in 0..8 {
            if crc & 1 != 0 {
                crc = (crc >> 1) ^ 0xA001;
            } else {
                crc >>= 1;
            }
        }
    }
    crc
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn standard_check_value() {
        // CRC-16/MODBUS catalogue check value for ASCII "123456789".
        assert_eq!(crc16(b"123456789"), 0x4B37);
    }

    #[test]
    fn read_holding_registers_example() {
        // 01 03 00 00 00 0A -> CRC bytes on the wire C5 CD (low byte first).
        let c = crc16(&[0x01, 0x03, 0x00, 0x00, 0x00, 0x0A]);
        assert_eq!(c.to_le_bytes(), [0xC5, 0xCD]);
    }
}
