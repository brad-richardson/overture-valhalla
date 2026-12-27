//! Names and route numbers in the same order as the Python converter.
use crate::Cell;
use regex::Regex;
use std::sync::LazyLock;

pub fn text(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for part in s.split(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)) {
        if !part.is_empty() {
            if !out.is_empty() {
                out.push(' ');
            }
            out.push_str(part);
        }
    }
    out
}

pub fn name(s: &str) -> String {
    text(s).replace(';', ",")
}

fn unique(list: &mut Vec<String>, item: String) {
    if !list.contains(&item) {
        list.push(item);
    }
}

fn split(s: &str) -> String {
    if !s.contains(';') {
        return text(s);
    }
    let mut parts = Vec::new();
    for part in s.split(';').map(text).filter(|s| !s.is_empty()) {
        unique(&mut parts, part);
    }
    parts.join(";")
}

pub fn labels(seg: Cell, t: f64, alternate_names: bool) -> [String; 6] {
    let names = seg.get("names");
    let rules = names.get("rules");
    let mut primary = names.get("primary").text();
    // A primary limited to a stretch (or promoted from an alternate) is not a default.
    let mut alternate_only = None;
    for r in rules.items().filter(|r| r.get("value").text() == primary) {
        let variant = r.get("variant").text();
        if variant == "common" && r.get("between").present() {
            alternate_only = Some(true);
            break;
        }
        if !r.get("language").present() {
            alternate_only =
                Some(alternate_only.unwrap_or(true) && matches!(variant, "short" | "alternate"));
        }
    }
    if alternate_only == Some(true) {
        primary = "";
    }

    let (mut left, mut right, mut official) = ("", "", "");
    let mut alternate = Vec::new();
    for r in rules
        .items()
        .filter(|r| r.covers(t) && !r.get("language").present())
    {
        let value = r.get("value").text();
        match r.get("variant").text() {
            "common" => match r.get("side").text() {
                "left" => left = value,
                "right" => right = value,
                "" | "name" => primary = value,
                _ => (),
            },
            "official" => official = value,
            _ if alternate_names => unique(&mut alternate, split(value)),
            _ => (),
        }
    }
    let [mut primary, mut left, mut right, mut official] =
        [primary, left, right, official].map(split);
    if !left.is_empty() || !right.is_empty() {
        if left.is_empty() {
            left.clone_from(&primary);
        }
        if right.is_empty() {
            right.clone_from(&primary);
        }
    }
    if official == primary {
        official.clear();
    }
    alternate.retain(|s| s != &primary);
    let mut alternate = alternate.join(";");
    let refs = route_refs(seg.get("routes"), t);
    for value in [&mut primary, &mut official, &mut alternate] {
        if !value.is_empty() && (!refs.is_empty() || value.contains(';')) {
            *value = value
                .split(';')
                .filter(|s| !refs.split(';').any(|r| r == *s))
                .collect::<Vec<_>>()
                .join(";");
        }
    }
    [primary, left, right, official, alternate, refs]
}

fn route_refs(routes: Cell, t: f64) -> String {
    let mut refs = Vec::new();
    let mut american = true;
    for route in routes
        .items()
        .filter(|r| r.get("ref").present() && r.covers(t))
    {
        let network: Vec<_> = route.get("network").text().split(':').collect();
        american &= network[0] == "US";
        unique(
            &mut refs,
            route_number(name(route.get("ref").text()), &network),
        );
    }
    if american && refs.len() > 1 {
        refs.sort_by_cached_key(|s| us_order(s));
    }
    refs.join(";")
}

// Python 3.14, Unicode 16. Each decimal block contains ten consecutive digits.
// Generated from [i for i in range(0x110000) if unicodedata.decimal(chr(i), None) == 0].
fn decimal(c: char) -> Option<u8> {
    if c.is_ascii() {
        return c.is_ascii_digit().then(|| c as u8 - b'0');
    }
    const ZEROS: &[u32] = &[
        0x30, 0x660, 0x6f0, 0x7c0, 0x966, 0x9e6, 0xa66, 0xae6, 0xb66, 0xbe6, 0xc66, 0xce6, 0xd66,
        0xde6, 0xe50, 0xed0, 0xf20, 0x1040, 0x1090, 0x17e0, 0x1810, 0x1946, 0x19d0, 0x1a80, 0x1a90,
        0x1b50, 0x1bb0, 0x1c40, 0x1c50, 0xa620, 0xa8d0, 0xa900, 0xa9d0, 0xa9f0, 0xaa50, 0xabf0,
        0xff10, 0x104a0, 0x10d30, 0x10d40, 0x11066, 0x110f0, 0x11136, 0x111d0, 0x112f0, 0x11450,
        0x114d0, 0x11650, 0x116c0, 0x116d0, 0x116da, 0x11730, 0x118e0, 0x11950, 0x11bf0, 0x11c50,
        0x11d50, 0x11da0, 0x11f50, 0x16130, 0x16a60, 0x16ac0, 0x16b50, 0x16d70, 0x1ccf0, 0x1d7ce,
        0x1d7d8, 0x1d7e2, 0x1d7ec, 0x1d7f6, 0x1e140, 0x1e2f0, 0x1e4f0, 0x1e5f1, 0x1e950, 0x1fbf0,
    ];
    let n = c as u32;
    let digit = n - ZEROS[ZEROS.partition_point(|&zero| zero <= n) - 1];
    (digit < 10).then_some(digit as u8)
}

// Python str.isdigit() also accepts these non-decimal digits (e.g. superscripts).
fn is_digit(c: char) -> bool {
    decimal(c).is_some()
        || matches!(c as u32, 0xb2..=0xb3 | 0xb9 | 0x1369..=0x1371 | 0x19da | 0x2070 | 0x2074..=0x2079 | 0x2080..=0x2089 | 0x2460..=0x2468 | 0x2474..=0x247c | 0x2488..=0x2490 | 0x24ea | 0x24f5..=0x24fd | 0x24ff | 0x2776..=0x277e | 0x2780..=0x2788 | 0x278a..=0x2792 | 0x10a40..=0x10a43 | 0x10e60..=0x10e68 | 0x11052..=0x1105a | 0x1f100..=0x1f10a)
}

fn us_order(s: &str) -> (u8, usize, String) {
    let rank = match s.split(' ').next() {
        _ if s.ends_with(" Hist") => 4,
        Some("I") => 0,
        Some("US") => 1,
        Some("CR" | "CTH") => 3,
        _ => 2,
    };
    // Match Python's integer ordering without a fixed-width parse or overflow.
    let mut digits = String::new();
    for c in s.chars() {
        if let Some(value) = decimal(c) {
            digits.push((b'0' + value) as char);
        } else if !digits.is_empty() {
            break;
        }
    }
    if digits.is_empty() {
        digits = i64::MAX.to_string();
    }
    let value = digits.trim_start_matches('0');
    (rank, value.len(), value.to_owned())
}

fn banner(s: &str) -> bool {
    matches!(
        s,
        "Business" | "Bypass" | "Alternate" | "Truck" | "Spur" | "Loop"
    )
}

// None for a state network, false for a subdivision inside a county.
fn county(state: &str, rest: &[&str]) -> Option<bool> {
    let place = *rest.first()?;
    if state.chars().count() != 2 || matches!(state, "US" | "NF" | "FS") {
        return None;
    }
    if rest.iter().any(|s| matches!(*s, "CR" | "CSAH" | "County")) {
        return Some(true);
    }
    const STATEWIDE: &str = "business bypass alternate truck spur loop beltway byway connector \
        detour express former freeway frontage future historic indian intercounty legislative link \
        local minimum_maintenance_state_forest named old parkway primary primary_urban rec \
        recreational rustic scenic secondary supplemental temporary tertiary thruway toll tour \
        town trunk turnpike unconstructed";
    let lower = place.to_lowercase();
    let upper = place.chars().any(char::is_uppercase) && !place.chars().any(char::is_lowercase);
    let named = !upper
        && !STATEWIDE.split_whitespace().any(|v| v == lower)
        && !matches!((state, place), ("TX", "Park") | ("VA", "Herndon"));
    if named || state == "OH" && place.chars().count() == 3 {
        Some(rest[1..].iter().all(|v| banner(v)))
    } else {
        None
    }
}

fn route_number(mut value: String, network: &[&str]) -> String {
    let numeric = value.starts_with(is_digit);
    if numeric {
        let letters = match network {
            ["MX", "MX", ..] => "MEX",
            ["MX", state]
            | ["CA", state @ ("BC" | "NB"), ..]
            | ["CA", "MB", state @ ("PTH" | "PR")] => *state,
            _ => "",
        };
        if !letters.is_empty() {
            return format!("{letters} {value}");
        }
    }
    let ["US", state, rest @ ..] = network else {
        return value;
    };
    let state = *state;
    if let Some(county) = county(state, rest) {
        static PREFIX: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(r"(?i)^(CR|CTH|CH|CSAH|PR)(?: |-?\d)").unwrap());
        if let Some(end) = PREFIX.find(&value).map(|m| m.end()) {
            value[..end].make_ascii_uppercase();
            return value;
        }
        if !county || state == "MI" || (matches!(state, "IL" | "SC") && !numeric) {
            return value;
        }
        let letters = match state {
            "WI" => "CTH",
            "LA" => "PR",
            _ => "CR",
        };
        let mut out = format!("{letters} {value}");
        for s in rest.iter().filter(|s| banner(s)) {
            out.push(' ');
            out.push_str(s);
        }
        return out;
    }

    if !(numeric || state == "MO" && rest == ["Supplemental"]) {
        return value;
    }
    let system = rest.first().copied().unwrap_or_default();
    let prefix = match (state, system) {
        ("TX", "FM" | "RM" | "Loop" | "Spur") | ("UT", "FA") | ("FL", "FR") => Some(system),
        ("TX", "Park") => Some("PR"),
        ("TX", "Beltway") => Some("BW"),
        ("VA", "Secondary") | ("TN", "primary" | "secondary") => Some("SR"),
        ("NE", "Spur") => Some("S-"),
        ("NE", "Link") => Some("L-"),
        _ => None,
    };
    let letters = prefix.unwrap_or_else(|| match state {
        "USFS" | "NFSR" | "NSFR" => match rest.last().copied() {
            Some(s @ ("FR" | "NF" | "NFR" | "FS")) => s,
            _ => "FR",
        },
        "FL" | "IN" | "NV" | "OH" | "UT" | "WA" => "SR",
        "MI" => "M",
        "NE" => "N-",
        _ => state,
    });
    let sep = if letters.ends_with('-') { "" } else { " " };
    let mut out = format!("{letters}{sep}{value}");
    // A network prefix consumes its first component (Loop 360).
    let suffix = rest
        .get(usize::from(prefix.is_some()))
        .copied()
        .unwrap_or_default();
    if banner(suffix) || matches!(suffix, "Historic" | "Toll" | "Old") {
        out.push(' ');
        out.push_str(if suffix == "Historic" { "Hist" } else { suffix });
    }
    out
}
