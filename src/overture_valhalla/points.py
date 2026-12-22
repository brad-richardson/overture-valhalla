"""Turn Overture infrastructure points (signals, stops, gates...) into Valhalla node attributes.

Overture does not link these points to roads, but in releases they sit exactly on a road vertex.
The schema has the kind of point as `class`. Which way a sign faces, and who may pass a gate, are only
in `source_tags`, as the source wrote them, so those are read with OSM's meaning, as Valhalla does.
"""

from __future__ import annotations

import re
from typing import NamedTuple

from .rules import (
    BIKE,
    BUS,
    CAR,
    EMERGENCY,
    EVERYONE,
    FOOT,
    HOV,
    MOPED,
    MOTOR,
    MOTORCYCLE,
    TAXI,
    TRUCK,
    WHEELCHAIR,
)

ALL = EVERYONE | WHEELCHAIR
# Valhalla node types (baldr/graphconstants.h)
PLAIN, GATE, BOLLARD, TOLL_BOOTH, MOTORWAY_JUNCTION, BORDER_CONTROL = 0, 1, 2, 3, 9, 10
SIGNAL, STOP, YIELD = 1, 2, 3
CONTROLS = {"traffic_signals": SIGNAL, "stop": STOP, "give_way": YIELD}
# As in Valhalla: a gate lets everybody through unless it says otherwise, a bollard stops vehicles
# other than bicycles, and a wall stops everybody.
BARRIERS = {
    **dict.fromkeys(("gate", "lift_gate", "swing_gate"), (GATE, ALL)),
    **dict.fromkeys(("bollard", "block", "chain", "cycle_barrier", "kissing_gate"),
                    (BOLLARD, FOOT | WHEELCHAIR | BIKE)),
    "jersey_barrier": (PLAIN, 0),
    "toll_booth": (TOLL_BOOTH, ALL),
    "border_control": (BORDER_CONTROL, ALL),
}  # fmt: skip
# Kinds with no class of their own arrive as `barrier`, with the kind in source_tags. As in
# Valhalla: `yes` is a gate, and one that isn't listed here is passed over.
OTHER_BARRIERS = {
    **dict.fromkeys(("yes", "sliding_beam"), BARRIERS["gate"]),
    **dict.fromkeys(("bar", "motorcycle_barrier"), BARRIERS["bollard"]),
    **dict.fromkeys(("fence", "wall", "barrier_board", "debris"), BARRIERS["jersey_barrier"]),
}
CLASSES = (*CONTROLS, *BARRIERS, "barrier", "motorway_junction")

# Broad tags first, so that narrower ones override them.
MODE_TAGS = {
    "motor_vehicle": MOTOR & ~EMERGENCY, "psv": BUS | TAXI, "motorcar": CAR | HOV | TAXI,
    "hgv": TRUCK, "bus": BUS, "taxi": TAXI, "motorcycle": MOTORCYCLE, "moped": MOPED,
    "emergency": EMERGENCY, "bicycle": BIKE, "foot": FOOT | WHEELCHAIR, "wheelchair": WHEELCHAIR,
}  # fmt: skip
NUMBER = re.compile(r"\d[\w./–-]*( [A-Z])?|[A-Z]\d*")
CLOSED = {"no", "none", "agricultural", "forestry", "discouraged"}
PRIVATE = {"private", "destination", "customers", "delivery", "permit", "residents"}


class Point(NamedTuple):
    control: int = 0  # SIGNAL, STOP or YIELD
    forward: int = 0  # it faces traffic going this way along the segment
    backward: int = 0
    minor: int = 0  # only the smaller road stops
    type: int = PLAIN
    access: int = ALL
    tagged_access: int = 0
    private: int = 0
    exit_number: str = ""
    exit_name: str = ""
    # Where one point numbers two exits. Valhalla has no place for these on a node: see graph.py.
    exit_left: str = ""
    exit_right: str = ""

    @property
    def splits(self) -> bool:
        """Valhalla only looks at who may pass where edges meet, so cut the road here."""
        return self.type not in (PLAIN, MOTORWAY_JUNCTION) or self.access != ALL


def _numbers(text: str | None) -> str:
    """The exit numbers in a side's `ref`: 29, 29B, 29 B, 14A-C, B or B1, but not the road or the place
    that some mappers put there, as in `I 93 North`."""
    return ";".join(n for n in map(str.strip, (text or "").split(";")) if NUMBER.fullmatch(n))


def read(kind: str, tags: dict | None, name: str | None = None) -> Point | None:
    """None if it does not affect anyone."""
    tags = tags or {}
    if kind == "motorway_junction":
        return Point(
            type=MOTORWAY_JUNCTION, exit_number=tags.get("ref", ""), exit_name=name or "",
            exit_left=_numbers(tags.get("ref:left")), exit_right=_numbers(tags.get("ref:right")),
        )  # fmt: skip
    if kind in CONTROLS:
        key = "traffic_signals:direction" if kind == "traffic_signals" else "direction"
        facing = tags.get(key)
        forward, backward = facing in ("forward", "both"), facing in ("backward", "reverse", "both")
        if kind != "traffic_signals" and facing and not (forward or backward) and kind not in tags:
            return None  # a compass direction, which says nothing about the road
        return Point(CONTROLS[kind], int(forward), int(backward), int(tags.get(kind) == "minor"))

    if kind == "barrier":
        if tags.get("barrier") not in OTHER_BARRIERS:
            return None
        node_type, access = OTHER_BARRIERS[tags["barrier"]]
    else:
        node_type, access = BARRIERS["gate" if tags.get("bollard") == "rising" else kind]
    general = tags.get("access")
    if general in CLOSED or general in ("emergency", "psv"):
        access = EMERGENCY if general == "emergency" else BUS | TAXI if general == "psv" else 0
    elif general and access:  # a wall stays a wall
        access = ALL
    if tags.get("vehicle") == "no":
        access &= FOOT | WHEELCHAIR
    tagged = general is not None
    for tag, modes in MODE_TAGS.items():
        if value := tags.get(tag):
            access = access & ~modes if value in CLOSED else access | modes
            tagged = True
    private = general in PRIVATE or tags.get("motor_vehicle") in PRIVATE
    return Point(type=node_type, access=access, tagged_access=int(tagged), private=int(private))
