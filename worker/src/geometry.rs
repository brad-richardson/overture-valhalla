//! Cut WKB LineStrings by distance along the WGS84 ellipsoid.
use crate::{Cell, Result};
const A: f64 = 6_378_137.;
const E2: f64 = 0.00669437999014;

#[derive(Default, Clone)]
pub struct Vertex<'a> {
    pub lon: f64,
    pub lat: f64,
    pub frac: f64,
    pub node: i64,
    pub connector: Option<&'a str>,
    pub cut: bool,
    pub stop: bool,
}

pub struct Line<'a> {
    pub vertices: Vec<Vertex<'a>>,
    length: f64,
}

// Correct the last bit of sqrt(x*x + y*y) using the rounding errors of the
// two products and their sum. Distances here are bounded by the input CRS.
fn norm(x: f64, y: f64) -> f64 {
    let (x, y) = if x.abs() > y.abs() { (x, y) } else { (y, x) };
    let a = x * x;
    let b = y * y;
    let sum = a + b;
    let h = sum.sqrt();
    if h == 0. {
        return 0.;
    }
    let error = (a - sum) + b + x.mul_add(x, -a) + y.mul_add(y, -b);
    h + (h.mul_add(-h, sum) + error) / (2. * h)
}
fn metres(a: &Vertex, b: &Vertex) -> f64 {
    let s = ((a.lat + b.lat) / 2.).to_radians().sin();
    // CPython evaluates sin(lat) ** 2 with libm pow. Folding this into
    // multiplication changed 117 way-map rows by a last bit on this host.
    let sin2 = s.powf(std::hint::black_box(2.0));
    let w = 1. - E2 * sin2;
    let east = A / w.sqrt();
    let north = east * (1. - E2) / w;
    norm(
        (b.lon - a.lon).to_radians() * east * (1. - sin2).sqrt(),
        (b.lat - a.lat).to_radians() * north,
    )
}

pub fn round7(v: f64) -> f64 {
    let scaled = v * 1e7;
    // Scaling can turn a near tie into an apparent tie. Round the original
    // floating-point value to seven decimal places in that case.
    if scaled.fract().abs() == 0.5 {
        format!("{v:.7}").parse().unwrap()
    } else {
        scaled.round_ties_even() / 1e7
    }
}

impl<'a> Line<'a> {
    pub fn new(bytes: &[u8]) -> Result<Self> {
        if bytes.len() < 9 || bytes[..5] != [1, 2, 0, 0, 0] {
            return Err("expected a little-endian LineString".into());
        }
        let n = u32::from_le_bytes(bytes[5..9].try_into()?) as usize;
        if n < 2 || bytes.len() != 9 + 16 * n {
            return Err("invalid line length".into());
        }
        let mut vertices = Vec::with_capacity(n);
        let mut length = 0.;
        for xy in bytes[9..].as_chunks::<16>().0 {
            let mut v = Vertex {
                lon: f64::from_le_bytes(xy[..8].try_into()?),
                lat: f64::from_le_bytes(xy[8..].try_into()?),
                ..Vertex::default()
            };
            if let Some(prev) = vertices.last() {
                length += metres(prev, &v);
            }
            v.frac = length;
            vertices.push(v);
        }
        if length > 0. {
            for v in &mut vertices {
                v.frac /= length;
            }
        }
        vertices[0].cut = true;
        vertices[n - 1].cut = true;
        vertices[n - 1].frac = 1.;
        Ok(Self { vertices, length })
    }

    pub fn cut(&mut self, at: f64, connector: Option<&'a str>, node: i64) -> bool {
        let vs = &mut self.vertices;
        let mut i = vs.partition_point(|v| v.frac < at);
        if i > 0 && (i == vs.len() || at - vs[i - 1].frac <= vs[i].frac - at) {
            let f = vs[i - 1].frac;
            i = vs.partition_point(|v| v.frac < f);
        }
        let v = &vs[i];
        let taken = connector.is_some() && v.connector.is_some() && connector != v.connector;
        if (v.frac - at).abs() * self.length > 1. || (taken && v.frac != at) {
            i = vs.partition_point(|v| v.frac <= at);
            let (a, b) = (&vs[i - 1], &vs[i]);
            let ratio = (at - a.frac) / (b.frac - a.frac);
            vs.insert(
                i,
                Vertex {
                    frac: at,
                    lon: a.lon + (b.lon - a.lon) * ratio,
                    lat: a.lat + (b.lat - a.lat) * ratio,
                    ..Vertex::default()
                },
            );
        } else if taken {
            return false;
        }
        let v = &mut vs[i];
        v.cut = true;
        if connector.is_some() && v.connector.is_none() {
            v.connector = connector;
            v.node = node;
            v.stop = true;
        }
        true
    }

    pub fn cut_rules(&mut self, seg: Cell) {
        for key in [
            "access_restrictions",
            "speed_limits",
            "road_flags",
            "road_surface",
            "subclass_rules",
            "level_rules",
            "routes",
            "names",
        ] {
            let rules = if key == "names" {
                seg.get(key).get("rules")
            } else {
                seg.get(key)
            };
            for rule in rules.items() {
                for at in rule.get("between").items().map(Cell::float) {
                    if at > 0. && at < 1. {
                        self.cut(at, None, 0);
                    }
                }
            }
        }
    }

    pub fn bearing(&self, idx: usize, step: isize) -> f64 {
        let v = &self.vertices[idx];
        let reach = 30. / if self.length == 0. { 1. } else { self.length };
        let mut last = v;
        let mut i = idx;
        let (lon, lat) = loop {
            i = i.wrapping_add_signed(step);
            let Some(next) = self.vertices.get(i) else {
                break (last.lon, last.lat);
            };
            let gone = (next.frac - v.frac).abs();
            if gone >= reach {
                let span = (next.frac - last.frac).abs();
                let r = 1. - (gone - reach) / if span == 0. { 1. } else { span };
                break (
                    last.lon + (next.lon - last.lon) * r,
                    last.lat + (next.lat - last.lat) * r,
                );
            }
            last = next;
        };
        let k = ((v.lat + lat) / 2.).to_radians().cos();
        ((lon - v.lon) * k).atan2(lat - v.lat).to_degrees()
    }
}
