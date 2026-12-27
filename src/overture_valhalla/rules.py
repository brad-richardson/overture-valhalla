"""Valhalla mode and restriction codes used by the resolver and graph inspection tools."""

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


def covers(between, t: float) -> bool:
    return not between or between[0] <= t <= between[1]


def modes_of(when: dict) -> int:
    if when.get("mode"):
        bits = 0
        for mode in when["mode"]:
            bits |= MODES.get(mode, 0)
        return bits
    # One-way streets arrive as "denied when heading backward" with no mode. Taken literally that
    # bans walking against traffic, so like Valhalla we read it as being about vehicles.
    return EVERYONE & ~FOOT if when.get("heading") else EVERYONE
