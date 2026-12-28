//! Directional access and speed rules for one piece.
//! A general allowance must preserve a directional ban or vehicle limit.
//! Overture can carry both on the same road, e.g. a low bridge with an
//! explicit truck designation. Only a rule with a matching scope reopens it.

use crate::{Cell, Result};
use num_traits::ToPrimitive;
use std::collections::{BTreeMap, BTreeSet};

// Valhalla access bits.
pub const CAR: i32 = 1;
pub const FOOT: i32 = 2;
pub const BIKE: i32 = 4;
pub const TRUCK: i32 = 8;
pub const EMERGENCY: i32 = 16;
pub const TAXI: i32 = 32;
pub const BUS: i32 = 64;
pub const HOV: i32 = 128;
pub const WHEELCHAIR: i32 = 256;
pub const MOPED: i32 = 512;
pub const MOTORCYCLE: i32 = 1024;
pub const MOTOR: i32 = CAR | TRUCK | EMERGENCY | TAXI | BUS | HOV | MOPED | MOTORCYCLE;
pub const EVERYONE: i32 = MOTOR | BIKE | FOOT;

fn modes_of(when: Cell) -> i32 {
    let named = when.get("mode");
    if !named.present() {
        // An unqualified one-way restriction still allows pedestrians.
        return if when.get("heading").present() {
            EVERYONE & !FOOT
        } else {
            EVERYONE
        };
    }
    named.items().fold(0, |bits, mode| {
        bits | match mode.text() {
            "vehicle" => MOTOR | BIKE,
            "motor_vehicle" => MOTOR,
            "car" => CAR | TAXI | HOV,
            "truck" | "hgv" => TRUCK,
            "bus" => BUS,
            "hov" => HOV,
            "motorcycle" => MOTORCYCLE,
            "emergency" => EMERGENCY,
            "bicycle" => BIKE,
            "foot" => FOOT,
            _ => 0,
        }
    })
}

const MAX_WEIGHT: i32 = 4;
const TIMED_DENIED: i32 = 7;
const TIMED_DESTINATION: i32 = 8;
const MAX_AXLES: i32 = 9;
const SHORT_TON: f64 = 0.90718474;

// A direct float-to-integer cast saturates on overflow and maps NaN to zero.
// Neither is a usable routing restriction.
fn checked_limit(value: f64, adjust: i64) -> Result<i64> {
    value
        .to_i64()
        .and_then(|v| v.checked_sub(adjust))
        .ok_or_else(|| "vehicle limit outside BIGINT range".into())
}

pub fn rounded_speed(value: f64) -> Result<i32> {
    value
        .round_ties_even()
        .to_i32()
        .ok_or_else(|| "speed outside INTEGER range".into())
}

// Keep diagnostics and the emitted restriction on the same set of modes.
fn limit_modes(kind: i32) -> i32 {
    if kind == MAX_AXLES {
        TRUCK
    } else {
        CAR | TRUCK | TAXI | BUS | HOV
    }
}

/// The largest allowed value in centimetres, tens of kg or axles.
fn limit(vehicle: Cell) -> Result<Option<(i32, i64)>> {
    let adjust = matches!(
        vehicle.get("comparison").text(),
        "greater_than_equal" | "less_than"
    ) as i64;
    let value = vehicle.get("value");
    let kind = match vehicle.get("dimension").text() {
        "height" => 1,
        "width" => 2,
        "length" => 3,
        "weight" => MAX_WEIGHT,
        "axle_count" => MAX_AXLES,
        _ => return Ok(None),
    };
    if value.is_null() {
        return Err("missing vehicle limit".into());
    }
    if kind == MAX_AXLES {
        return Ok(Some((kind, checked_limit(value.float(), adjust)?)));
    }
    let unit = match (kind == MAX_WEIGHT, vehicle.get("unit").text()) {
        (true, "oz") => 2.8349523125e-5,
        (true, "lb") => 0.45359237e-3,
        (true, "st") => SHORT_TON,
        (true, "lt") => 1.0160469088,
        (true, "g") => 1e-6,
        (true, "kg") => 1e-3,
        (true, "t") | (false, "m") => 1.0,
        (false, "in") => 0.0254,
        (false, "ft") => 0.3048,
        (false, "yd") => 0.9144,
        (false, "mi") => 1609.344,
        (false, "cm") => 0.01,
        (false, "km") => 1000.0,
        _ => return Ok(None),
    };
    let scaled = (value.float() * unit * 100.0).round_ties_even();
    Ok(Some((kind, checked_limit(scaled, adjust)?)))
}

// Order restrictions by type, value, modes, destination exemption and original time text.
type Restriction<'a> = (i32, i64, i32, i32, &'a str);

#[derive(Default)]
pub struct Access<'a> {
    pub modes: i32,
    pub destination: i32,
    pub truck_route: bool,
    pub restrictions: BTreeSet<Restriction<'a>>,
}

pub fn access<'a>(
    seg: Cell<'a>,
    default: i32,
    t: f64,
    heading: &str,
    skip: &mut BTreeSet<String>,
    inferences: &mut BTreeSet<&'static str>,
) -> Result<Access<'a>> {
    let mut allowed = default;
    let mut destination = 0;
    let mut truck_route = false;
    // Only a directional allowance can undo an earlier one-way restriction.
    let mut wrong_way = 0;
    let mut limits = BTreeMap::<(i32, i64), (i32, i32)>::new();
    let mut timed = Vec::new();
    for rule in seg.get("access_restrictions").items() {
        let when = rule.get("when");
        let direction = when.get("heading");
        if !rule.covers(t) || (!direction.is_null() && direction.text() != heading) {
            continue;
        }
        let named = when.get("mode");
        let denied = rule.get("access_type").text() == "denied";
        let mut modes = modes_of(when);
        if denied
            && direction.present()
            && !named.present()
            && matches!(
                seg.get("class").text(),
                "footway" | "pedestrian" | "steps" | "path"
            )
        {
            modes |= FOOT;
        }
        let (using, recognized) = (when.get("using"), when.get("recognized"));
        let purposes = using.present() || recognized.present();
        let during = when.get("during").text();
        let vehicles = when.get("vehicle");
        if vehicles.present() {
            // Combined "greater than" conditions originate from independent OSM limits.
            let conditions = vehicles.items().map(limit).collect::<Result<Vec<_>>>()?;
            if conditions.len() > 1 {
                if denied
                    && !purposes
                    && during.is_empty()
                    && conditions.iter().all(Option::is_some)
                    && vehicles
                        .items()
                        .all(|v| v.get("comparison").text().starts_with("greater"))
                {
                    inferences.insert("separate_vehicle_limits");
                    for key in conditions.into_iter().flatten() {
                        limits.entry(key).or_default().0 |= modes;
                    }
                } else {
                    skip.insert("access rule: combined vehicle conditions".into());
                }
                continue;
            }
            let Some(key) = conditions[0] else {
                skip.insert("access rule: combined vehicle conditions".into());
                continue;
            };
            let op = vehicles.items().next().unwrap().get("comparison").text();
            if !during.is_empty() {
                skip.insert("access rule: size limit at certain times".into());
            } else if denied && op.starts_with("greater") && !purposes {
                limits.entry(key).or_default().0 |= modes;
            } else if !denied && op.starts_with("less") && !purposes {
                limits.entry(key).or_default().0 |= modes & !allowed;
                allowed |= modes;
            } else if !denied && op.starts_with("greater") && purposes {
                let (restricted, exempt) = limits.entry(key).or_default();
                *restricted |= modes;
                *exempt |= modes;
            } else {
                skip.insert("access rule: vehicle condition Valhalla has no equivalent for".into());
            }
        } else if denied && purposes {
            skip.insert("access rule: denied only for some purposes or people".into());
        } else if !during.is_empty() {
            if denied {
                timed.push((TIMED_DENIED, modes, during));
            } else if modes & !allowed & (if named.present() { EVERYONE } else { default }) != 0 {
                skip.insert("access rule: closed road open at certain times".into());
            } else if purposes {
                timed.push((TIMED_DESTINATION, modes, during));
            }
        } else if denied && direction.present() {
            if !named.present() && modes & FOOT == 0 && allowed & FOOT != 0 {
                inferences.insert("pedestrians_exempt_from_oneway");
            }
            wrong_way |= modes;
        } else if denied
            || using
                .items()
                .chain(recognized.items())
                .any(|p| matches!(p.text(), "to_farm" | "for_forestry"))
        {
            allowed &= !modes;
            destination &= !modes;
        } else {
            if default != 0 && !named.present() {
                modes &= default | allowed;
            }
            allowed |= modes;
            if direction.present() {
                wrong_way &= !modes;
            } else if wrong_way & modes != 0 {
                inferences.insert("directional_ban_preserved");
            }
            if limits
                .iter()
                .any(|(&(kind, _), &(restricted, _))| restricted & modes & limit_modes(kind) != 0)
            {
                inferences.insert("vehicle_limit_preserved");
            }
            if purposes {
                if modes != 0 && recognized.items().any(|p| p.text() == "as_private") {
                    inferences.insert("private_as_destination");
                }
                destination |= modes;
            } else {
                destination &= !modes;
                if rule.get("access_type").text() == "designated"
                    && named.items().any(|m| {
                        m.text() == "hgv"
                            || (m.text() == "motor_vehicle"
                                && seg.get("class").text() == "motorway")
                    })
                {
                    truck_route = true;
                }
            }
        }
    }
    allowed &= !wrong_way;
    let mut restrictions = BTreeSet::new();
    for ((kind, mut value), (modes, exempt)) in limits {
        let checked = modes & allowed & limit_modes(kind);
        if kind == MAX_WEIGHT && seg.get("short_tons").flag() {
            value = checked_limit((value as f64 / SHORT_TON).round_ties_even(), 0)?;
        }
        for (bits, flag) in [(checked & !exempt, 0), (checked & exempt, 1)] {
            if bits != 0 {
                restrictions.insert((kind, value, bits, flag, ""));
            }
        }
    }
    for (kind, modes, during) in timed {
        let mut bits = modes & allowed;
        if bits != 0 {
            if bits & FOOT != 0 {
                bits |= WHEELCHAIR;
            }
            restrictions.insert((kind, 0, bits, 0, during));
        }
    }
    Ok(Access {
        modes: allowed,
        destination: destination & allowed,
        truck_route: truck_route && allowed & TRUCK != 0,
        restrictions,
    })
}

#[derive(Default)]
pub struct Speeds<'a> {
    pub car: f64,
    pub truck: f64,
    pub timed: BTreeSet<(i32, &'a str)>,
}

pub fn speeds<'a>(
    rules: Cell<'a>,
    t: f64,
    heading: &str,
    skip: &mut BTreeSet<String>,
) -> Result<Speeds<'a>> {
    let mut speeds = Speeds::default();
    for rule in rules.items() {
        let when = rule.get("when");
        let direction = when.get("heading");
        if !rule.covers(t) || (!direction.is_null() && direction.text() != heading) {
            continue;
        }
        if rule.get("min_speed").present() {
            skip.insert("speed limit: minimum speed".into());
        }
        if rule.get("is_max_speed_variable").flag() {
            skip.insert("speed limit: variable speed corridor".into());
        }
        let max = rule.get("max_speed");
        if max.is_null() {
            continue;
        }
        let unit = match max.get("unit").text() {
            "mph" => 1.609344,
            "km/h" => 1.0,
            _ => {
                skip.insert("speed limit: unknown unit".into());
                continue;
            }
        };
        let modes = modes_of(when);
        if ["vehicle", "using", "recognized"]
            .iter()
            .any(|key| when.get(key).present())
        {
            skip.insert("speed limit: for some vehicles, purposes or people".into());
        } else if modes & (CAR | TRUCK) == 0 {
            skip.insert("speed limit: only for modes other than car and truck".into());
        } else {
            let limit = max.get("value").i64() as f64 * unit;
            let during = when.get("during").text();
            if !during.is_empty() {
                if modes & CAR != 0 {
                    speeds.timed.insert((rounded_speed(limit)?, during));
                } else {
                    skip.insert("speed limit: timed, trucks only".into());
                }
                continue;
            }
            if modes & CAR != 0 {
                speeds.car = limit;
            }
            if modes & TRUCK != 0 {
                speeds.truck = limit;
            }
        }
    }
    if speeds.car == speeds.truck {
        speeds.truck = 0.0;
    }
    Ok(speeds)
}
