//! Infrastructure controls and barrier access masks in writer column order.
use crate::rules::{
    BIKE, BUS, CAR, EMERGENCY, EVERYONE, FOOT, HOV, MOPED, MOTOR, MOTORCYCLE, TAXI, TRUCK,
    WHEELCHAIR,
};
use crate::Cell;
use regex::Regex;
use std::sync::OnceLock;

const ALL: i32 = EVERYONE | WHEELCHAIR;
const WALK_CYCLE: i32 = FOOT | WHEELCHAIR | BIKE;
const JUNCTION: i32 = 9;

#[derive(Default)]
pub struct Point {
    pub numbers: [i32; 8],
    pub exit_number: String,
    pub exit_name: String,
    pub exit_left: String,
    pub exit_right: String,
}

impl Point {
    pub fn splits(&self) -> bool {
        !matches!(self.numbers[4], 0 | JUNCTION) || self.numbers[5] != ALL
    }
}

static NUMBER: OnceLock<Regex> = OnceLock::new();

pub fn number_pattern(alnum: &str) -> crate::Result<()> {
    let digits: String = crate::names::decimal_digits().iter().collect();
    let regex = Regex::new(&format!(
        r"^(?:[{digits}][{alnum}_./–-]*(?: [A-Z])?|[A-Z][{digits}]*)$"
    ))?;
    NUMBER.set(regex).unwrap();
    Ok(())
}

// Side-specific refs can also contain place or road names.
fn numbers(s: &str) -> String {
    let number = NUMBER.get().unwrap();
    s.split(';')
        .map(|v| v.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)))
        .filter(|v| number.is_match(v))
        .collect::<Vec<_>>()
        .join(";")
}

fn closed(s: &str) -> bool {
    matches!(
        s,
        "no" | "none" | "agricultural" | "forestry" | "discouraged"
    )
}

fn private(s: &str) -> bool {
    matches!(
        s,
        "private" | "destination" | "customers" | "delivery" | "permit" | "residents"
    )
}

pub fn read(point: Cell) -> Option<Point> {
    let kind = point.get("kind").text();
    let tags = point.get("tags");
    let tag = |key: &str| tags.get(key).text();
    if kind == "motorway_junction" {
        return Some(Point {
            numbers: [0, 0, 0, 0, JUNCTION, ALL, 0, 0],
            exit_number: tag("ref").into(),
            exit_name: point.get("name").text().into(),
            exit_left: numbers(tag("ref:left")),
            exit_right: numbers(tag("ref:right")),
        });
    }
    let control = match kind {
        "traffic_signals" => 1,
        "stop" => 2,
        "give_way" => 3,
        _ => 0,
    };
    if control != 0 {
        let facing = tag(if control == 1 {
            "traffic_signals:direction"
        } else {
            "direction"
        });
        let forward = matches!(facing, "forward" | "both");
        let backward = matches!(facing, "backward" | "reverse" | "both");
        if control != 1
            && !facing.is_empty()
            && !(forward || backward)
            && tags.map_entry(kind).is_none()
        {
            return None;
        }
        return Some(Point {
            numbers: [
                control,
                forward as i32,
                backward as i32,
                (tag(kind) == "minor") as i32,
                0,
                ALL,
                0,
                0,
            ],
            ..Point::default()
        });
    }

    let (node_type, mut access) = match kind {
        "barrier" => match tag("barrier") {
            "yes" | "sliding_beam" => (1, ALL),
            "bar" | "motorcycle_barrier" => (2, WALK_CYCLE),
            "fence" | "wall" | "barrier_board" | "debris" => (0, 0),
            _ => return None,
        },
        _ if tag("bollard") == "rising" => (1, ALL),
        "gate" | "lift_gate" | "swing_gate" => (1, ALL),
        "bollard" | "block" | "chain" | "cycle_barrier" | "kissing_gate" => (2, WALK_CYCLE),
        "jersey_barrier" => (0, 0),
        "toll_booth" => (3, ALL),
        "border_control" => (10, ALL),
        _ => return None,
    };
    let general = tag("access");
    access = match general {
        "emergency" => EMERGENCY,
        "psv" => BUS | TAXI,
        s if closed(s) => 0,
        "" => access,
        _ if access != 0 => ALL,
        _ => 0,
    };
    if tag("vehicle") == "no" {
        access &= FOOT | WHEELCHAIR;
    }
    // Apply broad tags before the more specific exceptions.
    let mut tagged = !tags.get("access").is_null();
    for (key, modes) in [
        ("motor_vehicle", MOTOR & !EMERGENCY),
        ("psv", BUS | TAXI),
        ("motorcar", CAR | HOV | TAXI),
        ("hgv", TRUCK),
        ("bus", BUS),
        ("taxi", TAXI),
        ("motorcycle", MOTORCYCLE),
        ("moped", MOPED),
        ("emergency", EMERGENCY),
        ("bicycle", BIKE),
        ("foot", FOOT | WHEELCHAIR),
        ("wheelchair", WHEELCHAIR),
    ] {
        let value = tag(key);
        if !value.is_empty() {
            access = if closed(value) {
                access & !modes
            } else {
                access | modes
            };
            tagged = true;
        }
    }
    let restricted = private(general) || private(tag("motor_vehicle"));
    Some(Point {
        numbers: [
            0,
            0,
            0,
            0,
            node_type,
            access,
            tagged as i32,
            restricted as i32,
        ],
        ..Point::default()
    })
}
