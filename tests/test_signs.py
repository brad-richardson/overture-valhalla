"""SIGNS=1: turns count the stop sign or signal that the driver meets, and no other."""

import json
import os
import shutil
import subprocess

import pytest
from conftest import deny, point, road

from overture_valhalla.loader import build
from overture_valhalla.runtime import BUILDER, STOCK

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(not shutil.which("docker"), reason="needs docker"),
]

M = 1 / 111_195  # a metre in degrees, at the equator


class Junction:
    """A main road going east, crossed by a side street. Drivers come from the west and turn left,
    into the side street. Distances are in metres, from the junction. `one_way`: the side street is the
    second of two carriageways, and the roads that come first lead the other way."""

    def __init__(self, n, cuts=(), signs=(), roads=(), one_way=False, lon=10):
        self.n, self.lat, self.lon = n, n * 0.02, lon
        at = sorted({-400, 0, 400, *(x for x, _ in cuts), *(x for x, _ in roads),
                     *(x for x, *_ in signs)})  # fmt: skip
        joined = [0, *(x for x, _ in cuts), *(x for x, _ in roads)]
        self.roads = [
            self.line("main", [(x, 0) for x in at], joined, cls="tertiary"),
            self.line("side", [(0, -400), (0, -10), (0, 0), (0, 10), (0, 400)], [0], across=True,
                      **self.only("forward", one_way)),
        ]  # fmt: skip
        for x, cls in [*cuts, *roads]:
            self.roads.append(
                self.line(f"{cls}{x}", [(x, -30), (x, 0), (x, 30)], [0], cls=cls, across=True,
                          **self.only("backward", one_way))
            )  # fmt: skip
        self.points = [self.sign(*s) for s in signs]

    def place(self, x, y):
        return (self.lon + x * M, self.lat + y * M)

    def line(self, name, places, joined, across=False, **kw):
        """`joined`: where it meets others, in metres east, or north if it runs `across`."""
        (x0, y0), (x1, y1) = places[0], places[-1]
        start, length = (y0, y1 - y0) if across else (x0, x1 - x0)
        on = [(f"{self.n}/{x0 if across else at}", (at - start) / length) for at in joined]
        return road(f"{self.n}/{name}", [self.place(*p) for p in places], on, **kw)

    @staticmethod
    def only(heading, one_way):
        other = {"forward": "backward", "backward": "forward"}[heading]
        return {"access_restrictions": [deny(heading=other)]} if one_way else {}

    def sign(self, x, kind, facing, y=0):
        key = "traffic_signals__direction" if kind == "traffic_signals" else "direction"
        return point(kind, self.place(x, y), **({key: facing} if facing else {}))

    def trip(self):
        return self.place(-150, 0), self.place(0, 150)


# What each junction tests, and what SIGNS=1 does to the turn: 1 makes it dearer, because the driver
# meets a sign; -1 makes it cheaper, because Valhalla had counted one that they don't meet; 0 nothing.
CROSSWALK, SIDE_ROAD = "footway", "residential"
CASES = {
    "a stop at the junction": (1, {"signs": [(-8, "stop", "forward")]}),
    "a light behind a crosswalk": (
        1, {"cuts": [(-10, CROSSWALK)], "signs": [(-20, "traffic_signals", "forward")]}),
    "a stop behind a crosswalk and a cycleway": (
        1, {"cuts": [(-8, CROSSWALK), (-16, "cycleway")], "signs": [(-22, "stop", "forward")]}),
    "a light on the crosswalk itself": (
        1, {"cuts": [(-10, CROSSWALK)], "signs": [(-10, "traffic_signals", "forward")]}),
    # Not right, but tiles don't say which way a light on a cut faces.
    "a light on the crosswalk itself, for the other direction": (
        1, {"cuts": [(-10, CROSSWALK)], "signs": [(-10, "traffic_signals", "backward")]}),
    "a stop for traffic leaving, at the road's far end": (
        -1, {"signs": [(-392, "stop", "backward")]}),
    "a stop for the cross street": (0, {"signs": [(0, "stop", "backward", 10)]}),
    "a light at a crosswalk mid-block": (
        0, {"cuts": [(-120, CROSSWALK)], "signs": [(-125, "traffic_signals", "forward")]}),
    "a light behind a crosswalk, for the other direction": (
        0, {"cuts": [(-10, CROSSWALK)], "signs": [(-20, "traffic_signals", "backward")]}),
    "a stop before a side road that comes first": (
        0, {"roads": [(-14, SIDE_ROAD)], "signs": [(-20, "stop", "forward")]}),
    "a stop before the first of two one-way carriageways": (
        0, {"roads": [(-14, SIDE_ROAD)], "signs": [(-20, "stop", "forward")], "one_way": True}),
    "no sign at all": (0, {"cuts": [(-10, CROSSWALK)]}),
    # Move the same approach across the tile seam at longitude 10 and into the tile.
    "stop across tile boundary": (1, {"lon": 10 + 4 * M, "signs": [(-8, "stop", "forward")]}),
    "stop inside tile": (1, {"lon": 10.01, "signs": [(-8, "stop", "forward")]}),
    "unsigned across tile boundary": (0, {"lon": 10 + 4 * M}),
    "unsigned inside tile": (0, {"lon": 10.01}),
}  # fmt: skip


@pytest.fixture(scope="module")
def volume(image):
    name = f"overture-valhalla-test-signs-{os.getpid()}"
    yield name
    subprocess.run(["docker", "volume", "rm", "-f", name], check=False, capture_output=True)


def docker(*args):
    return subprocess.run(
        ["docker", "run", "--rm", *args], check=True, capture_output=True, text=True
    )


def costs(volume, trips):
    """What Valhalla thinks each trip costs."""
    bodies = [
        json.dumps({"costing": "auto", "directions_type": "none",
                    "locations": [{"lon": x, "lat": y} for x, y in trip]})
        for trip in trips
    ]  # fmt: skip
    script = (
        'for body; do valhalla_service /tiles/valhalla.json route "$body" 2>/dev/null; echo; done'
    )
    done = docker(
        "-v", f"{volume}:/tiles:ro", "--entrypoint", "bash", STOCK, "-c", script, "-", *bodies
    )
    replies = [json.loads(x) for x in done.stdout.splitlines() if x.startswith("{")]
    assert len(replies) == len(trips), done.stdout
    return [r["trip"]["summary"]["cost"] for r in replies]


def test_turns_count_the_signs_that_the_driver_meets(project, volume):
    junctions = [Junction(n, **layout) for n, (_, layout) in enumerate(CASES.values())]
    cfg, out = project(
        mine=[r for j in junctions for r in j.roads],
        points=[p for j in junctions for p in j.points],
    )
    build(cfg, out)
    trips = [j.trip() for j in junctions]

    def tiles(**env):
        flags = [x for k, v in {"TIMEZONES": 0, **env}.items() for x in ("-e", f"{k}={v}")]
        done = docker(*flags, "-v", f"{out}:/load:ro", "-v", f"{volume}:/tiles", BUILDER)
        return costs(volume, trips), "turns corrected" in done.stderr

    (before, ran), (after, corrected) = tiles(), tiles(SIGNS=1)
    assert (ran, corrected) == (False, True)  # off unless asked for
    got = {
        case: round(b - a, 2) for case, a, b in zip(CASES, before, after, strict=True)
    }  # fmt: skip
    assert {case: (d > 0) - (d < 0) for case, d in got.items()} == {
        case: want for case, (want, _) in CASES.items()
    }, got
    # Exercise stock and corrected tiles against their own unsigned controls.
    # A new release can start charging for the stop even when the optional pass
    # has no further effect. Review the two deltas independently at each layout.
    stock, patched = (dict(zip(CASES, costs, strict=True)) for costs in (before, after))
    for layout in ("inside tile", "across tile boundary"):
        signed, plain = f"stop {layout}", f"unsigned {layout}"
        stock_delta = stock[signed] - stock[plain]
        patched_delta = patched[signed] - patched[plain]
        assert abs(stock_delta) < 0.1, (layout, stock_delta, patched_delta)
        assert patched_delta > 0.1, (layout, stock_delta, patched_delta)
