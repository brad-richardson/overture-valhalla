"""Evaluate Overture's scoped rules for one uniform piece of a segment.

Overture says the last matching rule wins. We follow that, except that a general "allowed" does
not cancel an earlier one-way, size or time restriction. Releases are full of one-way streets
written as [denied: backward, allowed: hgv] and low bridges written as [denied: height > 12 ft,
designated: hgv]. Read literally, those send trucks the wrong way and into the bridge. Only a rule
with the same scope reopens them. See docs/findings.md.

Modes are handled together as Valhalla access bits. Anything Valhalla cannot hold is passed to
`skip` with a reason.
"""

from __future__ import annotations

from typing import NamedTuple

# Valhalla access bits (baldr/graphconstants.h)
CAR, FOOT, BIKE, TRUCK, EMERGENCY, TAXI, BUS, HOV, WHEELCHAIR, MOPED, MOTORCYCLE = (
    1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024,
)  # fmt: skip
MOTOR = CAR | TRUCK | EMERGENCY | TAXI | BUS | HOV | MOPED | MOTORCYCLE
EVERYONE = MOTOR | BIKE | FOOT
MODES = {
    "vehicle": MOTOR | BIKE, "motor_vehicle": MOTOR, "car": CAR | TAXI | HOV, "truck": TRUCK,
    "hgv": TRUCK, "bus": BUS, "hov": HOV, "motorcycle": MOTORCYCLE, "emergency": EMERGENCY,
    "bicycle": BIKE, "foot": FOOT,
}  # fmt: skip

# Valhalla access restriction types
MAX_HEIGHT, MAX_WIDTH, MAX_LENGTH, MAX_WEIGHT = 1, 2, 3, 4
TIMED_DENIED, TIMED_DESTINATION, MAX_AXLES = 7, 8, 9
LIMIT = {"height": MAX_HEIGHT, "width": MAX_WIDTH, "length": MAX_LENGTH, "weight": MAX_WEIGHT}
LIMITED = CAR | TRUCK | TAXI | BUS | HOV  # the only modes Valhalla checks sizes for

METRES = {"in": 0.0254, "ft": 0.3048, "yd": 0.9144, "mi": 1609.344, "cm": 0.01, "m": 1, "km": 1000}
TONNES = {"oz": 2.8349523125e-5, "lb": 0.45359237e-3, "st": 0.90718474, "lt": 1.0160469088,
          "g": 1e-6, "kg": 1e-3, "t": 1}  # fmt: skip
KMH = {"mph": 1.609344, "km/h": 1.0}
# Valhalla closes OSM's agricultural and forestry roads to everyone. Every other purpose or status
# (delivery, private, permit...) means "only if your trip ends here".
CLOSED_PURPOSES = {"to_farm", "for_forestry"}


class Restriction(NamedTuple):
    """A size limit or a time-based rule, as Valhalla stores them beside the access bits."""

    kind: int
    value: int
    modes: int
    except_destination: int
    during: str


class Access(NamedTuple):
    modes: int
    destination: int  # modes that may enter only to reach a destination
    truck_route: bool
    restrictions: frozenset[Restriction]


class Speeds(NamedTuple):
    car: float | None
    truck: float | None
    timed: frozenset[tuple[int, str]]  # (km/h, during)


def covers(between, t: float) -> bool:
    return not between or between[0] <= t <= between[1]


def value_at(rules, t: float, key: str = "value", default=None):
    """The value of the last rule covering t."""
    for rule in reversed(rules or []):
        if covers(rule["between"], t):
            return rule[key]
    return default


def modes_of(when: dict) -> int:
    if when.get("mode"):
        bits = 0
        for mode in when["mode"]:
            bits |= MODES.get(mode, 0)
        return bits
    # One-way streets arrive as "denied when heading backward" with no mode. Taken literally that
    # bans walking against traffic, so like Valhalla we read it as being about vehicles.
    return EVERYONE & ~FOOT if when.get("heading") else EVERYONE


def _limit(v: dict) -> tuple[int, int] | None:
    """(restriction type, largest allowed value) in Valhalla's units: cm, 10 kg or axles."""
    inclusive = v["comparison"] in ("greater_than_equal", "less_than")
    if v["dimension"] == "axle_count":
        return MAX_AXLES, int(v["value"]) - inclusive
    units = TONNES if v["dimension"] == "weight" else METRES
    if v["dimension"] not in LIMIT or v["unit"] not in units:
        return None
    return LIMIT[v["dimension"]], round(v["value"] * units[v["unit"]] * 100) - inclusive


WALKWAYS = ("footway", "pedestrian", "steps", "path")  # a one-way counts for people on foot too


def access(rules, default: int, t: float, heading: str, skip, road: str | None = None) -> Access:
    allowed, destination, truck_route = default, 0, False
    wrong_way = 0  # modes denied in this heading, until a rule for this heading allows them
    limits: dict[tuple[int, int], list[int]] = {}  # (type, value) -> [modes, modes exempt]
    timed = []
    for rule in rules or []:
        when = rule["when"] or {}
        if not covers(rule["between"], t) or when.get("heading") not in (None, heading):
            continue
        modes, denied = modes_of(when), rule["access_type"] == "denied"
        if road in WALKWAYS and denied and when.get("heading") and not when.get("mode"):
            modes |= FOOT  # nobody else is there for a one-way to be about
        purposes = {*(when.get("using") or []), *(when.get("recognized") or [])}

        if vehicle := when.get("vehicle"):
            # Read as the schema says, "denied when taller than 8 ft and longer than 24 ft" lets in
            # a vehicle that is only one of those. But the conversion from OSM merges separate
            # tags into one rule like this (as on the Merritt Parkway), so each is its own limit.
            each = [_limit(v) for v in vehicle]
            if (len(vehicle) > 1 and denied and not purposes and not when.get("during") and all(each)
                    and all(v["comparison"].startswith("greater") for v in vehicle)):  # fmt: skip
                for found in each:
                    limits.setdefault(found, [0, 0])[0] |= modes
                continue
            found = each[0] if len(vehicle) == 1 else None
            too_big = vehicle[0]["comparison"].startswith("greater")
            small_enough = vehicle[0]["comparison"].startswith("less")
            if not found:
                skip("access rule: combined vehicle conditions")
            elif when.get("during"):
                skip("access rule: size limit at certain times")
            elif denied and too_big and not purposes:
                limits.setdefault(found, [0, 0])[0] |= modes
            elif not denied and small_enough and not purposes:
                if modes & ~allowed:
                    limits.setdefault(found, [0, 0])[0] |= modes & ~allowed
                    allowed |= modes
            elif not denied and too_big and purposes:  # too big, unless your trip ends here
                limit = limits.setdefault(found, [0, 0])
                limit[0] |= modes
                limit[1] |= modes
            else:
                skip("access rule: vehicle condition Valhalla has no equivalent for")
            continue

        if denied and purposes:
            skip("access rule: denied only for some purposes or people")
        elif when.get("during"):
            # Valhalla ignores time rules when a request has no date, so a road that opens only at
            # certain times has to stay closed or it would be open to everybody, always.
            if denied:
                timed.append((TIMED_DENIED, modes, when["during"]))
            elif modes & ~allowed & (EVERYONE if when.get("mode") else default):
                skip("access rule: closed road open at certain times")
            elif purposes:
                timed.append((TIMED_DESTINATION, modes, when["during"]))
        elif denied and when.get("heading"):
            wrong_way |= modes
        elif denied or purposes & CLOSED_PURPOSES:
            allowed &= ~modes
            destination &= ~modes
        else:
            if default and not when.get("mode"):
                # Allowed with no mode, from OSM's access=yes, access=private and the like, says
                # which of the road's usual users may use it. As in Valhalla's own build, it doesn't
                # let cars onto a footpath.
                modes &= default | allowed
            allowed |= modes
            if when.get("heading"):
                wrong_way &= ~modes
            destination = destination | modes if purposes else destination & ~modes
            # From hgv=designated. OSM's motor_vehicle=designated says nothing about trucks, but
            # Overture has only that when a road has both tags, as many motorways do.
            named = when.get("mode") or []
            hgv = "hgv" in named or (road == "motorway" and "motor_vehicle" in named)
            if rule["access_type"] == "designated" and hgv and not purposes:
                truck_route = True

    allowed &= ~wrong_way
    found = []
    for (kind, value), (modes, exempt) in limits.items():
        checked = modes & allowed & (TRUCK if kind == MAX_AXLES else LIMITED)
        for bits, flag in ((checked & ~exempt, 0), (checked & exempt, 1)):
            if bits:
                found.append(Restriction(kind, value, bits, flag, ""))
    for kind, modes, during in timed:
        bits = modes & allowed
        if bits:
            found.append(Restriction(kind, 0, bits | (WHEELCHAIR if bits & FOOT else 0), 0, during))
    return Access(allowed, destination & allowed, truck_route and bool(allowed & TRUCK),
                  frozenset(found))  # fmt: skip


def speeds(rules, t: float, heading: str, skip) -> Speeds:
    car = truck = None
    timed = []
    for rule in rules or []:
        when = rule["when"] or {}
        if not covers(rule["between"], t) or when.get("heading") not in (None, heading):
            continue
        if rule.get("min_speed"):
            skip("speed limit: minimum speed")
        if rule.get("is_max_speed_variable"):
            skip("speed limit: variable speed corridor")
        if not rule["max_speed"]:
            continue
        unit = rule["max_speed"]["unit"]
        modes = modes_of(when)
        if unit not in KMH:
            skip("speed limit: unknown unit")
        elif when.get("vehicle") or when.get("using") or when.get("recognized"):
            skip("speed limit: for some vehicles, purposes or people")
        elif not modes & (CAR | TRUCK):
            skip("speed limit: only for modes other than car and truck")
        else:
            limit = rule["max_speed"]["value"] * KMH[unit]
            if when.get("during"):
                if modes & CAR:
                    timed.append((round(limit), when["during"]))
                else:
                    skip("speed limit: timed, trucks only")
                continue
            if modes & CAR:
                car = limit
            if modes & TRUCK:
                truck = limit
    return Speeds(car, truck if truck != car else None, frozenset(timed))
