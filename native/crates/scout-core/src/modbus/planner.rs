//! Read-block planner: coalesce many point reads into few requests.
//!
//! The current Python adapter issues one request per signal, which loads
//! devices and serial links unnecessarily. The planner groups points of the
//! same table into blocks that respect the specification limits and an
//! optional, smaller per-device limit.
//!
//! **Gaps.** Bridging unused addresses reduces request count but some
//! devices answer the whole block with exception 0x02 (Illegal Data Address)
//! if any address in the range is unmapped. The default `max_gap` is
//! therefore 0 (contiguous only); raise it per device once the register map
//! is confirmed.

use super::address::Table;
use super::pdu::{PduError, ReadRequest};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Point {
    pub table: Table,
    /// 0-based PDU address of the first register/bit.
    pub address: u16,
    /// Registers (or bits) occupied by the point.
    pub count: u16,
}

#[derive(Debug, Clone, Copy, Default)]
pub struct PlanOptions {
    /// Maximum number of unrequested addresses allowed between points in one block.
    pub max_gap: u16,
    /// Optional device-specific ceiling (e.g. 64 registers). Capped at the spec limit.
    pub max_quantity: Option<u16>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Block {
    pub request: ReadRequest,
    /// Indices into the input slice of the points satisfied by this block.
    pub members: Vec<usize>,
}

impl Block {
    /// Offset of a point inside this block's response data.
    pub fn offset_of(&self, p: &Point) -> usize {
        (p.address - self.request.address) as usize
    }
}

pub fn plan(points: &[Point], opts: PlanOptions) -> Result<Vec<Block>, PduError> {
    let mut idx: Vec<usize> = (0..points.len()).collect();
    idx.sort_by_key(|&i| (points[i].table, points[i].address, points[i].count));

    let mut blocks = Vec::new();
    let mut cur: Option<(Table, u32, u32, Vec<usize>)> = None; // table, start, end(excl), members

    let limit_for = |t: Table| -> u16 {
        let spec = t.read_function().max_quantity();
        opts.max_quantity.map_or(spec, |m| m.clamp(1, spec))
    };

    let flush = |c: (Table, u32, u32, Vec<usize>), blocks: &mut Vec<Block>| -> Result<(), PduError> {
        let (t, s, e, m) = c;
        let req = ReadRequest::new(t.read_function(), s as u16, (e - s) as u16)?;
        blocks.push(Block { request: req, members: m });
        Ok(())
    };

    for i in idx {
        let p = points[i];
        if p.count == 0 {
            return Err(PduError::InvalidRequest(format!("point #{i} has zero length")));
        }
        let limit = limit_for(p.table) as u32;
        if p.count as u32 > limit {
            return Err(PduError::InvalidRequest(format!(
                "point #{i} spans {} items, more than the per-request limit {limit}",
                p.count
            )));
        }
        let ps = p.address as u32;
        let pe = ps + p.count as u32;
        if pe > 0x1_0000 {
            return Err(PduError::InvalidRequest(format!("point #{i} runs past address 65535")));
        }
        match cur.take() {
            Some((t, s, e, mut m))
                if t == p.table && ps <= e + opts.max_gap as u32 && pe.max(e) - s <= limit =>
            {
                m.push(i);
                cur = Some((t, s, e.max(pe), m));
            }
            Some(c) => {
                flush(c, &mut blocks)?;
                cur = Some((p.table, ps, pe, vec![i]));
            }
            None => cur = Some((p.table, ps, pe, vec![i])),
        }
    }
    if let Some(c) = cur {
        flush(c, &mut blocks)?;
    }
    Ok(blocks)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hr(a: u16, c: u16) -> Point {
        Point { table: Table::HoldingRegister, address: a, count: c }
    }

    #[test]
    fn contiguous_points_merge() {
        let pts = [hr(0, 2), hr(2, 2), hr(4, 1)];
        let b = plan(&pts, PlanOptions::default()).unwrap();
        assert_eq!(b.len(), 1);
        assert_eq!(b[0].request.address, 0);
        assert_eq!(b[0].request.quantity, 5);
    }

    #[test]
    fn gaps_split_by_default_and_merge_when_allowed() {
        let pts = [hr(0, 1), hr(3, 1)];
        assert_eq!(plan(&pts, PlanOptions::default()).unwrap().len(), 2);
        let b = plan(&pts, PlanOptions { max_gap: 2, max_quantity: None }).unwrap();
        assert_eq!(b.len(), 1);
        assert_eq!(b[0].request.quantity, 4);
        assert_eq!(b[0].offset_of(&pts[1]), 3);
    }

    #[test]
    fn respects_limits_and_tables() {
        let mut pts: Vec<Point> = (0..300).map(|a| hr(a, 1)).collect();
        pts.push(Point { table: Table::InputRegister, address: 0, count: 2 });
        let b = plan(&pts, PlanOptions::default()).unwrap();
        // 300 HR -> 125 + 125 + 50, plus 1 IR block
        assert_eq!(b.len(), 4);
        assert!(b.iter().all(|x| x.request.quantity <= 125));
        let b2 = plan(&pts, PlanOptions { max_gap: 0, max_quantity: Some(64) }).unwrap();
        assert!(b2.iter().all(|x| x.request.quantity <= 64));
    }

    #[test]
    fn overlapping_points_share_block() {
        let pts = [hr(10, 4), hr(11, 2)];
        let b = plan(&pts, PlanOptions::default()).unwrap();
        assert_eq!(b.len(), 1);
        assert_eq!((b[0].request.address, b[0].request.quantity), (10, 4));
        assert_eq!(b[0].members.len(), 2);
    }

    #[test]
    fn point_cannot_straddle_block_limit() {
        // 124 + a 2-register point that would make 126 -> new block
        let pts = [hr(0, 124), hr(124, 2)];
        let b = plan(&pts, PlanOptions::default()).unwrap();
        assert_eq!(b.len(), 2);
        assert_eq!(b[1].request.address, 124);
    }

    #[test]
    fn oversize_point_rejected() {
        assert!(plan(&[hr(0, 126)], PlanOptions::default()).is_err());
    }
}
