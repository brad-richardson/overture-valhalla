//! Convert segments within one part. Cut at every connector and rule boundary.
//! Join adjacent pieces of a segment with the same attributes, retaining their
//! junction nodes. The coordinator resolves cross-part turns and signs.
use crate::{
    geometry::{round7, Line},
    names,
    output::{Tables, Value::*},
    points, way, Cell, Options, Result,
};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Default)]
pub struct Stats {
    pub sources: BTreeMap<String, usize>,
    pub ways: i64,
    pub limits: usize,
}
pub struct Worker {
    pub stats: Stats,
    pub node: i64,
    pub first_way: i64,
    pub options: Options,
    pub out: Tables,
}
impl Worker {
    pub fn convert(&mut self, seg: Cell) -> Result<()> {
        let mut line = Line::new(seg.get("wkb").blob())?;
        let mut skip = BTreeSet::new();
        // Record each interpretation once even when both directions or several runs use it.
        let mut inferences = BTreeSet::new();
        if seg.get("roundabout").flag() {
            inferences.insert("roundabout_from_geometry");
        }
        for (c, n) in seg.get("connectors").items().zip(seg.get("nodes").items()) {
            if !line.cut(
                c.get("at").float(),
                Some(c.get("connector_id").text()),
                n.i64(),
            ) {
                skip.insert("connector: another connector is at the same position".into());
            }
        }
        line.cut_rules(seg);
        let mut exits = BTreeMap::new();
        let points: Vec<_> = seg
            .get("points")
            .items()
            .map(|p| ((round7(p.get("x").float()), round7(p.get("y").float())), p))
            .collect();
        for (i, v) in line.vertices.iter_mut().enumerate() {
            if v.node == 0 {
                self.node += 1;
                v.node = self.node;
            }
            if points.is_empty() {
                continue;
            }
            let pos = (round7(v.lon), round7(v.lat));
            if let Some(p) = points
                .iter()
                .rev()
                .find(|x| x.0 == pos)
                .and_then(|x| points::read(x.1))
            {
                if p.splits() {
                    v.cut = true;
                    v.stop = true;
                }
                self.out
                    .points
                    .row([Long(v.node)].into_iter().chain(p.numbers.map(Int)).chain([
                        Text(&names::text(&p.exit_number)),
                        Text(&names::name(&p.exit_name)),
                    ]))?;
                if !p.exit_left.is_empty() || !p.exit_right.is_empty() {
                    exits.insert(i, p);
                }
            }
        }
        let id = seg.get("id").text();
        let source = seg.get("source").text();
        let referenced = seg.get("referenced").flag();
        let vs = &line.vertices;
        let mut runs: Vec<(usize, usize, way::Way)> = Vec::new();
        let mut start = 0;
        for end in 1..vs.len() {
            if !vs[end].cut {
                continue;
            }
            let a = start;
            start = end;
            if vs[a].frac >= vs[end].frac {
                continue;
            }
            let t = (vs[a].frac + vs[end].frac) / 2.;
            let Some(w) = way::make(seg, t, &self.options, &mut skip, &mut inferences)? else {
                continue;
            };
            if let Some((first, last, prev)) = runs.last_mut() {
                if !referenced
                    && *last == a
                    && *prev == w
                    && ![*first, a, end].iter().any(|key| exits.contains_key(key))
                {
                    *last = end;
                    continue;
                }
            }
            runs.push((a, end, w));
        }
        if !runs.is_empty() {
            *self.stats.sources.entry(source.to_owned()).or_default() += 1;
        }
        for (a, b, w) in runs {
            let (start, end) = (&vs[a], &vs[b]);
            let way = self.first_way + self.stats.ways;
            self.stats.ways += 1;
            let out = &mut self.out;
            out.ways.row(
                [Long(way)]
                    .into_iter()
                    .chain(w.labels.iter().map(|s| Text(s)))
                    .chain(w.columns.map(Int))
                    .chain([
                        Int(self.options.drive_on_right as i32),
                        Text(id),
                        Text(source),
                        Float(start.frac),
                        Float(end.frac),
                    ]),
            )?;
            for (k, v) in vs[a..=b].iter().enumerate() {
                out.waynodes.row([
                    Long(way),
                    Int(k as i32),
                    Long(v.node),
                    Float(round7(v.lon)),
                    Float(round7(v.lat)),
                    Int((k == 0 || a + k == b || v.stop) as i32),
                ])?;
            }
            self.stats.limits += w.restrictions.len();
            for (index, (kind, val, modes, dir, except, during)) in
                w.restrictions.into_iter().enumerate()
            {
                out.access.row([
                    Long(way),
                    Int(kind),
                    Long(val),
                    Int(modes),
                    Int(dir),
                    Int(except),
                    Text(&names::text(&during)),
                    Int(index as i32),
                ])?;
            }
            for (index, (kmh, during)) in w.timed.into_iter().enumerate() {
                out.speeds.row([
                    Long(way),
                    Int(kmh),
                    Text(&names::text(&during)),
                    Int(index as i32),
                ])?;
            }
            for (idx, step) in [(a, 1), (b, -1)] {
                if let Some(point) = exits.get(&idx) {
                    let away = line.bearing(idx, step);
                    for (leaves, open) in [
                        (true, w.cars[(step < 0) as usize]),
                        (false, w.cars[(step > 0) as usize]),
                    ] {
                        if open {
                            out.branches.row([
                                Long(vs[idx].node),
                                Long(way),
                                Bit(leaves),
                                Float(if leaves { away } else { away + 180. }),
                                Bit(w.columns[2] != 0),
                                Text(&names::text(&point.exit_left)),
                                Text(&names::text(&point.exit_right)),
                                Text(id),
                                Text(source),
                            ])?;
                        }
                    }
                }
            }
            if referenced {
                out.pieces.row([
                    Text(id),
                    Long(way),
                    Optional(start.connector),
                    Optional(end.connector),
                    Float(start.frac),
                    Float(end.frac),
                    Bit(w.cars[0]),
                    Bit(w.cars[1]),
                ])?;
            }
        }
        for reason in inferences {
            self.out
                .inferences
                .row([Text(id), Text(source), Text(reason)])?;
        }
        for reason in skip {
            self.out
                .skipped
                .row([Text(id), Text(source), Text(&reason)])?;
        }
        Ok(())
    }
}
