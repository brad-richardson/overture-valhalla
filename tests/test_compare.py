import itertools
import shutil
import tomllib
from pathlib import Path

import pytest
from conftest import deny, road

from overture_valhalla import lookup
from overture_valhalla.compare import (
    BROKEN,
    DISTANCE,
    FASTER,
    NEITHER,
    REPAIRED,
    SLOWER,
    WITHIN,
    Build,
    Change,
    Made,
    Trip,
    alarms,
    compare,
    differences,
    kind,
    read_trips,
    report,
    summary,
    travel,
)
from overture_valhalla.loader import build
from overture_valhalla.runtime import BUILDER, serve

CHECKS = Path(__file__).parent.parent / "checks"
# A block about 1.1 km wide and 2.2 km high. West is the short way from near A to near D.
A, B, C, D = (10.0, 1.0), (10.01, 1.0), (10.01, 1.02), (10.0, 1.02)
TRIP = Trip("t", "auto", (10.001, 1.0), (10.001, 1.02))


def block(**west):
    return [
        road("south", [A, B], [("a", 0.0), ("b", 1.0)]),
        road("east", [B, C], [("b", 0.0), ("c", 1.0)]),
        road("north", [D, C], [("d", 0.0), ("c", 1.0)]),
        *(
            [road("west", [A, D], [("a", 0.0), ("d", 1.0)], **west)]
            if west != {"gone": True}
            else []
        ),
    ]


@pytest.fixture
def builds(project, tmp_path):
    """Build two versions of the same roads."""

    def make(old, new):
        folders = []
        for name, roads in (("old", old), ("new", new)):
            cfg, _ = project(mine=roads)
            build(cfg, tmp_path / name)
            folders.append(tmp_path / name)
        return folders

    return make


def made(minutes, km=5.0):
    return Made(minutes * 60, km, (), ("???o}@",))


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (made(20), made(20), WITHIN),
        (made(20), made(21.5), WITHIN),  # under 10%
        (made(2), made(2.9), WITHIN),  # under a minute
        (made(20), made(25), SLOWER),
        (made(25), made(20), FASTER),
        (made(20), made(20, 7), DISTANCE),
        (made(20), None, BROKEN),
        (None, made(20), REPAIRED),
        (None, None, NEITHER),
    ],
)
def test_kinds_of_change(old, new, expected):
    assert kind(old, new) == expected


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"access_restrictions": [deny(mode=["motor_vehicle"])]},
         ["auto closed forward", "auto closed backward"]),
        ({"access_restrictions": [deny(heading="backward")]}, ["auto closed backward"]),
        ({"speed_limits": [{"max_speed": {"value": 20, "unit": "km/h"}}]}, ["speed 35 to 20 km/h"]),
    ],
)  # fmt: skip
def test_differences_are_named(builds, change, words):
    old, new = (
        Build(b).segments({"west", "east"}, "auto") for b in builds(block(), block(**change))
    )
    assert differences(old["west"], new["west"], "auto") == words
    assert differences(old["east"], new["east"], "auto") == []


def test_a_lost_join_is_found_though_the_road_itself_is_unchanged(builds):
    loose = [*block(gone=True), road("west", [A, D], [("a", 0.0), ("elsewhere", 1.0)])]
    old, new = (Build(b).segments({"west"}, "auto")["west"] for b in builds(block(), loose))
    assert (old.joins, new.joins) == (2, 1)
    assert differences(old, new, "auto") == ["fewer joins with other roads"]


def test_a_road_with_a_new_id_on_the_same_line_is_not_a_cause(builds):
    renamed = [r if r["id"] != "west" else {**r, "id": "west-2"} for r in block()]
    old, new = (Build(b) for b in builds(block(), renamed))
    assert new.matching_lines(old, {"west"}) == {"west": ("west-2",)}
    assert new.matching_lines(old, set()) == {}


def test_report_and_alarms():
    cause = (("west", ("segment ID absent from the new build",)),)
    changes = [Change(TRIP._replace(id=f"t{i}"), made(20), made(30), cause) for i in range(2)]
    changes.append(Change(TRIP._replace(id="gone"), made(9), None))
    changes += [Change(TRIP, made(20), made(20))] * 17
    text = report("1", "2", {"here": changes})
    assert "| here | auto | 20 | 19 | 1 | 0 | 0 | 17 | 2 | 0 | 0 | 0 | 0.0% |" in text
    assert "| segment ID absent from the new build | 2 | 1 | `west` |" in text
    assert "9 min, 5.0 km to no route" in text
    assert alarms({"here": changes}) == [
        "here, auto: 1 of 20 trips broken", "here, auto: 2 of 20 trips slower"]  # fmt: skip
    assert alarms({"here": changes[3:]}) == []


def test_every_city_has_trips_inside_its_area():
    regions = tomllib.loads((CHECKS / "regions.toml").read_text())
    assert {p.stem for p in (CHECKS / "trips").glob("*.csv")} == regions.keys()
    for city, region in regions.items():
        west, south, east, north = region["bbox"]
        trips = read_trips(CHECKS / "trips" / f"{city}.csv")
        assert len({t.id for t in trips}) == len(trips) == 400
        pad = 0.02  # a road that crosses the edge can have its middle outside
        for x, y in (p for t in trips for p in (t.start, t.end)):
            assert west - pad <= x <= east + pad and south - pad <= y <= north + pad


@pytest.mark.docker
@pytest.mark.skipif(not shutil.which("docker"), reason="needs docker")
def test_trips_on_two_builds(builds, image):
    assert image == BUILDER
    trips = [TRIP, TRIP._replace(id="walk", mode="pedestrian")]
    closed = {"access_restrictions": [deny(mode=["motor_vehicle"])]}
    old, new = builds(block(), block(**closed))
    drive, walk = compare(old, new, trips)
    assert (drive.kind, walk.kind) == (SLOWER, WITHIN)
    assert drive.causes[0] == ("west", ("auto closed forward", "auto closed backward"))
    assert drive.old.segments == ("south", "west", "north")
    # Both builds assign IDs starting at one. A stale map can still contain every requested ID.
    with serve(old) as call, pytest.raises(lookup.ValhallaError, match="does not match"):
        travel(call, new / "way_map.parquet", [TRIP])

    island = [r for r in block() if r["id"] in ("south", "north")]
    old, new = builds(block(), island)
    drive, _ = compare(old, new, trips)
    assert (drive.kind, drive.new) == (BROKEN, None)
    assert ("west", ("segment ID absent from the new build",)) in drive.causes
    assert [c.kind for c in compare(new, old, trips)] == [REPAIRED, REPAIRED]


def _encode(points):
    """The inverse of Valhalla's polyline6, for the test below."""
    out, last = [], (0, 0)
    for lon, lat in points:
        now = (round(lat * 1e6), round(lon * 1e6))
        for d in (now[0] - last[0], now[1] - last[1]):
            v = ~(d << 1) if d < 0 else d << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        last = now
    return "".join(out)


def test_a_long_route_is_traced_in_pieces():
    # Points about 1.1 km apart along the equator, 270 km in all.
    line = [(round(i * 0.01, 2), 0.0) for i in range(244)]
    assert lookup._decode(_encode(line)) == line
    pieces = lookup._pieces(line)
    assert [len(p) for p in pieces] == [90, 90, 66]  # 89 steps of 1.11 km fit in 100 km
    assert all(a[-1] == b[0] for a, b in itertools.pairwise(pieces))
    asked = []

    def call(action, body):
        asked.append(len(body["shape"]))
        return {"edges": [{"way_id": 7}, {"way_id": len(asked)}]}

    route = {"trip": {"legs": [{"shape": _encode(line)}]}}
    assert lookup.ways(call, route) == [7, 1, 7, 2, 7, 3]
    assert asked == [90, 90, 66]


def test_reachability_and_changes_are_counted_independently():
    base = made(20, 10)
    different = base._replace(shapes=("other",))
    changes = [
        Change(TRIP, base, different),  # only the returned shape changed
        Change(TRIP, base, different._replace(seconds=1500, km=12)),
        Change(TRIP, base, made(22, 11)),  # exactly 10% for both
        Change(TRIP, made(2, 2), made(3, 2.5)),  # exactly 60 seconds and 500 m
        Change(TRIP, base, None),
        Change(TRIP, None, base),
        Change(TRIP, None, None),
    ]
    (row,) = summary(changes)
    assert row["both"] == 4
    assert row[BROKEN] == row[REPAIRED] == row[NEITHER] == 1
    assert row[WITHIN] == 3
    assert row["shape"] == 2
    assert row[SLOWER] == row[DISTANCE] == 1


def test_no_route_on_either_side_has_no_time_or_shape_comparison():
    neither = Change(TRIP, None, None)
    (row,) = summary([neither])
    assert row["median_time_difference"] is None
    assert row[WITHIN] == row["shape"] == row["both"] == 0
    assert row[NEITHER] == 1
    assert alarms({"here": [neither]}) == []
    assert "—" in report("old", "new", {"here": [neither]})
    zero = Change(TRIP, made(0), made(1))
    assert summary([zero])[0]["median_time_difference"] is None


def test_comparison_keeps_the_route_shape_and_return_visits(tmp_path):
    import duckdb

    mapping = tmp_path / "map.parquet"
    with duckdb.connect() as con:
        con.execute(
            """COPY (SELECT * FROM (VALUES (1, 'a'), (2, 'a'), (3, 'b')) AS t(way_id, segment_id))
               TO ? (FORMAT parquet, KV_METADATA {ov_build_id: '77'})""",
            [str(mapping)],
        )
    shape = _encode([A, B, C, B, A])

    def call(action, body):
        if action == "route":
            return {"trip": {"summary": {"time": 15, "length": 2}, "legs": [{"shape": shape}]}}
        return {"osm_changeset": 77, "edges": [{"way_id": i} for i in (1, 2, 3, 2, 1)]}

    assert travel(call, mapping, [TRIP])[TRIP.id] == Made(15, 2, ("a", "b", "a"), (shape,))


def test_divergence_preserves_return_visits_and_handles_an_insert():
    before = made(3)._replace(segments=("s", "w", "s", "n"))
    after = made(3)._replace(segments=("s", "n"))
    assert Change(TRIP, before, after).divergence == {"index": 1, "before": ("w", "s"), "after": ()}
    assert Change(TRIP, after, before).divergence == {"index": 1, "before": (), "after": ("w", "s")}
    assert Change(TRIP, after, after).divergence is None
    assert Change(TRIP, before, None).divergence is None


def test_split_and_join_even_when_the_new_vertex_is_absent_in_the_original(builds):
    from overture_valhalla.compare import explain
    from overture_valhalla.validation import result

    mid = (10.0, 1.01)
    split = [
        *block(gone=True),
        road("low", [A, mid], [("a", 0.0), ("m", 1.0)]),
        road("high", [D, mid], [("d", 0.0), ("m", 1.0)]),
    ]
    old, new = builds(block(), split)
    before = {"t": made(3)._replace(segments=("south", "west", "north"))}
    after = {"t": made(3)._replace(segments=("south", "low", "high", "north"))}
    (change,) = explain(old, new, [TRIP], before, after)
    assert change.kind == WITHIN
    assert change.matches == (("west", "high"), ("west", "low"))
    assert not change.causes
    assert result(change)["divergence"] == {
        "index": 1,
        "before": ("west",),
        "after": ("low", "high"),
    }
    (reverse,) = explain(new, old, [TRIP], after, before)
    assert reverse.matches == (("high", "west"), ("low", "west"))
    assert not reverse.causes


def test_partial_overlap_or_shared_endpoints_cannot_cover_a_lost_road(builds):
    old, new = builds(
        block(),
        [
            *block(gone=True),
            road("short", [A, (10.0, 1.019)], [("a", 0.0), ("m", 1.0)]),
        ],
    )
    assert not Build(new).matching_lines(Build(old), {"west"})


def test_changed_rule_survives_a_rename_when_the_detour_avoids_it(builds):
    from overture_valhalla.compare import explain

    roads = block(access_restrictions=[deny(mode=["motor_vehicle"])])
    roads[-1]["id"] = "renamed"
    old, new = builds(block(), roads)
    before = {"t": made(3)._replace(segments=("south", "west", "north"))}
    after = {"t": made(5)._replace(segments=("south", "east", "north"))}
    (change,) = explain(old, new, [TRIP], before, after)
    assert change.matches == (("west", "renamed"),)
    assert "auto access differs" in report("old", "new", {"city": [change]})
    assert "segment ID absent" not in report("old", "new", {"city": [change]})


def test_different_segment_lengths_do_not_establish_a_speed_change(builds):
    from overture_valhalla.compare import explain

    mid = (10.0, 1.01)
    split = [
        *block(gone=True),
        road(
            "low",
            [A, mid],
            [("a", 0.0), ("m", 1.0)],
            speed_limits=[{"max_speed": {"value": 20, "unit": "km/h"}}],
        ),
        road("high", [mid, D], [("m", 0.0), ("d", 1.0)]),
    ]
    old, new = builds(split, block())
    before = {"t": made(3)._replace(segments=("low", "high"))}
    after = {"t": made(3)._replace(segments=("west",))}
    (change,) = explain(old, new, [TRIP], before, after)
    assert len(change.matches) == 2
    assert not change.causes


def test_one_way_change_on_an_equivalent_line(builds):
    from overture_valhalla.compare import explain

    roads = block(access_restrictions=[deny(heading="backward")])
    roads[-1]["id"] = "one-way"
    old, new = builds(block(), roads)
    before = {"t": made(3)._replace(segments=("west",))}
    after = {"t": made(3)._replace(segments=("one-way",))}
    (change,) = explain(old, new, [TRIP], before, after)
    assert "auto access differs" in str(change.causes)


def test_compare_builds_without_a_sorted_export(project, tmp_path, monkeypatch):
    from contextlib import contextmanager

    config, _ = project(mine=block())
    old, new = tmp_path / "old", tmp_path / "new"
    build(config, old)
    build(config, new, export_map=False)

    @contextmanager
    def server(folder, *, timezones):
        def call(action, body):
            if action == "route":
                return {
                    "trip": {
                        "summary": {"time": 15, "length": 2},
                        "legs": [{"shape": _encode([A, B])}],
                    }
                }
            return {"osm_changeset": lookup.map_id(folder), "edges": [{"way_id": 1}]}

        yield call

    monkeypatch.setattr("overture_valhalla.compare.serve", server)
    assert compare(old, new, [TRIP])[0].kind == WITHIN
