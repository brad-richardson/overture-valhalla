//! Attributes shared by every edge of a Valhalla way.

use crate::rules::{
    access, rounded_speed, speeds, Access, BIKE, CAR, EVERYONE, FOOT, MOPED, TRUCK,
};
use crate::{names, Cell, Options, Result};
use std::collections::BTreeSet;

// Valhalla use values.
const ROAD: i32 = 0;
const TRACK: i32 = 3;
const DRIVEWAY: i32 = 4;
const ALLEY: i32 = 5;
const PARKING: i32 = 6;
const LIVING_STREET: i32 = 10;
const SERVICE: i32 = 11;
const CYCLEWAY: i32 = 20;
const SIDEWALK: i32 = 24;
const FOOTWAY: i32 = 25;
const STEPS: i32 = 26;
const PATH: i32 = 27;
const PEDESTRIAN: i32 = 28;
const BRIDLEWAY: i32 = 29;
const CROSSING: i32 = 32;
const OTHER: i32 = 40;
const FERRY: i32 = 41;
const CONSTRUCTION: i32 = 43;

/// Road class, use, default speed in km/h, modes, surface.
fn defaults(class: &str) -> (i32, i32, i32, i32, i32) {
    match class {
        "motorway" => (0, ROAD, 105, EVERYONE & !(FOOT | BIKE | MOPED), 0),
        "trunk" => (1, ROAD, 90, EVERYONE, 0),
        "primary" => (2, ROAD, 75, EVERYONE, 0),
        "secondary" => (3, ROAD, 60, EVERYONE, 0),
        "tertiary" => (4, ROAD, 50, EVERYONE, 0),
        "unclassified" => (5, ROAD, 40, EVERYONE, 0),
        "residential" => (6, ROAD, 35, EVERYONE, 0),
        "living_street" => (7, LIVING_STREET, 25, EVERYONE, 0),
        "service" => (7, SERVICE, 25, EVERYONE, 0),
        "track" => (7, TRACK, 15, EVERYONE, 4),
        "pedestrian" => (7, PEDESTRIAN, 25, FOOT, 3),
        "footway" => (7, FOOTWAY, 25, FOOT, 3),
        "steps" => (7, STEPS, 25, FOOT | BIKE, 1),
        "path" => (7, PATH, 25, FOOT | BIKE, 3),
        "cycleway" => (7, CYCLEWAY, 25, BIKE, 1),
        "bridleway" => (7, BRIDLEWAY, 25, 0, 3),
        "unknown" => (7, OTHER, 25, 0, 1),
        _ => panic!("unknown road class {class}"),
    }
}

#[derive(Clone, PartialEq, Eq)]
pub struct Way {
    pub labels: [String; 6],
    pub columns: [i32; 22],
    pub restrictions: Vec<(i32, i64, i32, i32, i32, String)>,
    pub timed: Vec<(i32, String)>,
    pub cars: [bool; 2],
}

fn value_at(rules: Cell, t: f64) -> Option<Cell> {
    rules
        .items()
        .rfind(|rule| rule.covers(t))
        .map(|rule| rule.get("value"))
}

pub fn make(
    seg: Cell,
    t: f64,
    options: &Options,
    skip: &mut BTreeSet<String>,
    inferences: &mut BTreeSet<&'static str>,
) -> Result<Option<Way>> {
    let class = seg.get("class").text();
    let ferry = seg.get("subtype").text() == "water";
    let (road_class, mut usage, mut kmh, default, surface) = if ferry {
        (
            2,
            FERRY,
            0,
            if options.cars_on_ferries {
                EVERYONE
            } else {
                FOOT | BIKE
            },
            0,
        )
    } else {
        defaults(class)
    };
    let subclass = value_at(seg.get("subclass_rules"), t)
        .unwrap_or_else(|| seg.get("subclass"))
        .text();
    usage = match subclass {
        "driveway" => {
            kmh = 12;
            DRIVEWAY
        }
        "alley" => ALLEY,
        "parking_aisle" => PARKING,
        "sidewalk" => SIDEWALK,
        "crosswalk" => CROSSING,
        "cycle_crossing" => CYCLEWAY,
        _ => usage,
    };
    let surface = match value_at(seg.get("road_surface"), t).map(Cell::text) {
        Some("paved" | "metal") => 0,
        Some("paving_stones") => 1,
        Some("dirt") => 4,
        Some("unpaved" | "gravel") => 5,
        _ if usage == CROSSING => 1,
        _ => surface,
    };
    let mut forward = access(seg, default, t, "forward", skip, inferences)?;
    let mut backward = access(seg, default, t, "backward", skip, inferences)?;
    let modes = forward.modes | backward.modes;
    if modes == 0 {
        skip.insert(if default == 0 {
            format!("{class}: no rule says who may use it")
        } else {
            "closed to everyone".into()
        });
        return Ok(None);
    }
    if !ferry && usage != STEPS {
        if modes & (FOOT | CAR) == 0
            && modes & BIKE != 0
            && !matches!(usage, TRACK | LIVING_STREET | SERVICE)
        {
            usage = CYCLEWAY;
        } else if modes == FOOT && matches!(usage, ROAD | BRIDLEWAY | DRIVEWAY | ALLEY | PARKING) {
            usage = PEDESTRIAN;
        }
    }
    let cycle_lane = if matches!(usage, CYCLEWAY | FOOTWAY | PATH) && modes & BIKE != 0 {
        if modes & FOOT == 0 {
            3
        } else if usage == CYCLEWAY {
            2
        } else {
            1
        }
    } else {
        0
    };

    let mut link = subclass == "link";
    let (mut tunnel, mut bridge, mut indoor) = (false, false, false);
    for rule in seg.get("road_flags").items().filter(|r| r.covers(t)) {
        for flag in rule.get("values").items() {
            match flag.text() {
                "is_link" => link = true,
                "is_tunnel" => tunnel = true,
                "is_bridge" => bridge = true,
                "is_indoor" => indoor = true,
                "is_under_construction" => {
                    usage = CONSTRUCTION;
                    forward = Access::default();
                    backward = Access::default();
                }
                _ => {}
            }
        }
    }

    // Emit common limits first, then forward-only and backward-only limits in key order.
    let mut restrictions = Vec::new();
    let (f, b) = (&forward.restrictions, &backward.restrictions);
    for (dir, &(kind, value, bits, except, during)) in f
        .intersection(b)
        .map(|r| (0, r))
        .chain(f.difference(b).map(|r| (1, r)))
        .chain(b.difference(f).map(|r| (2, r)))
    {
        restrictions.push((kind, value, bits, dir, except, during.to_owned()));
    }

    let limits = seg.get("speed_limits");
    let ahead = speeds(limits, t, "forward", skip)?;
    let back = speeds(limits, t, "backward", skip)?;
    let cars = [forward.modes & CAR != 0, backward.modes & CAR != 0];
    let timed = match cars {
        [true, true] if ahead.timed != back.timed => {
            skip.insert("speed limit: timed, different in each direction".into());
            BTreeSet::new()
        }
        [true, _] => ahead.timed,
        [false, true] => back.timed,
        _ => BTreeSet::new(),
    };
    let timed = timed
        .into_iter()
        .map(|(speed, when)| (speed, when.to_owned()))
        .collect();
    let users = if modes & CAR != 0 { CAR } else { modes };
    let destination = forward.destination | backward.destination;
    let driveway = matches!(subclass, "driveway" | "parking_aisle");
    let (a, b) = (ahead.car.min(140.0), back.car.min(140.0));
    let speed = if a != 0.0 {
        a
    } else if b != 0.0 {
        b
    } else {
        kmh as f64
    };
    let level = value_at(seg.get("level_rules"), t).map_or(0, |c| c.i64() as i32);
    let columns = [
        road_class,
        usage,
        link as i32,
        forward.modes,
        backward.modes,
        (destination & users == users || driveway) as i32,
        (destination & TRUCK != 0 || driveway) as i32,
        (forward.truck_route || backward.truck_route) as i32,
        rounded_speed(speed)?,
        rounded_speed(a)?,
        rounded_speed(b)?,
        rounded_speed(ahead.car.max(back.car))?,
        rounded_speed(ahead.truck)?,
        rounded_speed(back.truck)?,
        surface,
        tunnel as i32,
        bridge as i32,
        indoor as i32,
        level,
        cycle_lane,
        ferry as i32,
        seg.get("roundabout").flag() as i32,
    ];
    Ok(Some(Way {
        labels: names::labels(seg, t, options.alternate_names),
        columns,
        restrictions,
        timed,
        cars,
    }))
}
