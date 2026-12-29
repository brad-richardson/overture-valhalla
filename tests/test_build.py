import json
import math
from itertools import pairwise

import duckdb
import pytest
from conftest import deny, parquet, point, road, when

from overture_valhalla import inputs, loader, lookup
from overture_valhalla.graph import TURNING
from overture_valhalla.loader import SchemaError, build
from overture_valhalla.rules import (
    BIKE,
    BUS,
    CAR,
    EVERYONE,
    FOOT,
    HOV,
    MOPED,
    TAXI,
    TRUCK,
    WHEELCHAIR,
)  # fmt: skip

# Expected Valhalla node types and access bits.
GATE, BOLLARD, MOTORWAY_JUNCTION = 1, 2, 9
ALL = EVERYONE | WHEELCHAIR
LIMITED = CAR | TRUCK | TAXI | BUS | HOV
LINE = [(0, 0), (0.001, 0), (0.002, 0)]
ENDS = [("a", 0.0), ("b", 1.0)]


def result(project, *rows, **kw):
    cfg, out = project(mine=list(rows), **kw)
    build(cfg, out)
    return out


def table(out, name):
    """Rows of every part of a table, in order."""
    return [
        {key: f"{v:.7f}" if key in ("lon", "lat") else str(v) for key, v in row.items()}
        for path in sorted(out.glob(f"{name}.*.parquet"))
        for row in parquet(path)
    ]


def ways(out):
    """Ways joined with the segment each came from, in order."""
    pieces = {r["way_id"]: r for r in parquet(out / "way_map.parquet")}
    return [{**w, **pieces[int(w["way_id"])]} for w in table(out, "ways")]


def modes(way):
    return int(way["modes_forward"]), int(way["modes_backward"])


def ends(out):
    """way id -> (first node, last node)"""
    found = {}
    for n in table(out, "waynodes"):
        found.setdefault(int(n["way_id"]), []).append(n["node_id"])
    return {w: (ids[0], ids[-1]) for w, ids in found.items()}


def edges(out):
    """(way id, first node, last node) of each edge Valhalla makes: ways split at their nodes."""
    found, edge = [], None
    for n in table(out, "waynodes"):
        if n["shape_index"] == "0":
            way = int(n["way_id"])
        elif n["intersection"] == "1":
            found.append((way, edge, n["node_id"]))
        if n["intersection"] == "1":
            edge = n["node_id"]
    return found


def skipped(out):
    return {(r["segment_id"], r["reason"]) for r in parquet(out / "skipped.parquet")}


def inferences(out, reason):
    return [
        row["segment_id"] for row in parquet(out / "inferences.parquet") if row["reason"] == reason
    ]


def test_only_required_columns_and_any_string_id(project):
    out = result(project, road("my road/ä 1", LINE, ENDS))
    (way,) = ways(out)
    assert (way["segment_id"], way["source"]) == ("my road/ä 1", "mine")
    assert (*modes(way), way["name"]) == (EVERYONE, EVERYONE, "")
    assert parquet(out / "inferences.parquet") == []
    assert skipped(out) == set()


def test_cut_at_connectors_and_shared_between_sources(project):
    cfg, out = project(
        base=[road("base", LINE, [*ENDS, ("mid", 0.5)])],
        mine=[road("side", [(0.001, 0), (0.001, 0.001)], [("mid", 0.0), ("end", 1.0)])],
    )
    build(cfg, out)
    # The two halves of base are alike, so they are one way, with a node where side joins it.
    assert [(w["segment_id"], w["from_frac"], w["to_frac"]) for w in ways(out)] == [
        ("base", 0.0, 1.0), ("side", 0.0, 1.0)]  # fmt: skip
    (_, a, mid), (_, mid2, b), (_, mid3, end) = edges(out)
    assert mid == mid2 == mid3
    assert len({a, mid, b, end}) == 4


def test_crossing_without_a_shared_connector_does_not_join(project):
    out = result(
        project,
        road("ground", LINE, ENDS),
        road("bridge", [(0.001, -0.001), (0.001, 0), (0.001, 0.001)], [("c", 0.0), ("d", 1.0)]),
    )
    nodes = table(out, "waynodes")
    middle = {n["node_id"] for n in nodes if (n["lon"], n["lat"]) == ("0.0010000", "0.0000000")}
    assert len(middle) == 2


def test_later_source_replaces_same_id(project):
    cfg, out = project(
        base=[road("x", LINE, ENDS, names={"primary": "Old"})],
        mine=[road("x", LINE, [*ENDS, ("gate", 0.25)], names={"primary": "New"})],
    )
    assert build(cfg, out)["replaced"] == 1
    assert [(w["name"], w["source"]) for w in ways(out)] == [("New", "mine")]
    cut = [n for n in table(out, "waynodes") if n["intersection"] == "1"][1]
    assert float(cut["lon"]) == pytest.approx(0.0005)


def test_connectors_close_together_stay_separate(project):
    # 0.0001 of 222 m is 2 cm, well inside the distance at which a cut reuses a vertex.
    out = result(project, road("x", LINE, [*ENDS, ("m", 0.5), ("n", 0.5001)]),
                 road("y", [(0.001, 0), (0.001, 0.001)], [("n", 0.0), ("z", 1.0)]))  # fmt: skip
    (_, a, m), (_, m2, n), (_, n2, b), (_, n3, z) = edges(out)
    assert m == m2 and n == n2 == n3 and len({a, m, n, b, z}) == 5
    assert skipped(out) == set()


def test_two_connectors_on_one_spot_is_reported(project):
    out = result(project, road("x", LINE, [*ENDS, ("m", 0.5), ("n", 0.5)]))
    assert skipped(out) == {("x", "connector: another connector is at the same position")}


def rule(kind, between=None, **kw):
    return {"access_type": kind, "when": when(**kw) if kw else None, "between": between}


def access_of(project, *rules, cls="residential"):
    """(modes forward, modes backward) of a road with these access rules."""
    (way,) = ways(result(project, road("x", LINE, ENDS, cls=cls, access_restrictions=list(rules))))
    return modes(way)


BACKWARD = rule("denied", heading="backward")


@pytest.mark.parametrize(
    "rules, forward, backward",
    [
        ([rule("denied"), rule("allowed", mode=["car"])], CAR | TAXI | HOV, CAR | TAXI | HOV),
        ([rule("denied", mode=["bicycle"])], EVERYONE & ~BIKE, EVERYONE & ~BIKE),
        # One-way streets are about vehicles, so people may still walk either way.
        ([BACKWARD], EVERYONE, FOOT),
        # Releases write one-way streets like this. The general rule must not reopen them...
        ([BACKWARD, rule("allowed", mode=["hgv"])], EVERYONE, FOOT),
        ([BACKWARD, rule("allowed")], EVERYONE, FOOT),
        # ...but a rule for that heading does, which is the schema's own example.
        ([BACKWARD, rule("allowed", heading="backward", mode=["bus"])], EVERYONE, FOOT | BUS),
        ([rule("denied", recognized=["as_private"]), rule("denied", mode=["hgv"])],
         EVERYONE & ~TRUCK, EVERYONE & ~TRUCK),
    ],
)  # fmt: skip
def test_access_rules(project, rules, forward, backward):
    assert access_of(project, *rules) == (forward, backward)


def test_inferences_count_source_segments_once_across_pieces_and_directions(project, monkeypatch):
    monkeypatch.setattr(loader, "PART", 1)
    connectors = [*ENDS, ("mid", 0.5)]
    general = rule("allowed", mode=["hgv"])
    private = rule("allowed", recognized=["as_private"])
    cfg, out = project(
        mine=[
            road("both", LINE, connectors, access_restrictions=[BACKWARD, general, private]),
            road(
                "explicit",
                LINE,
                ENDS,
                access_restrictions=[
                    deny(heading="backward", mode=["vehicle"]),
                    rule("allowed", heading="backward", mode=["bus"]),
                ],
            ),
            road("walk", LINE, ENDS, cls="footway", access_restrictions=[BACKWARD]),
        ],
    )
    summary = build(cfg, out, export_map=False)
    expected = {
        "directional_ban_preserved": 1,
        "pedestrians_exempt_from_oneway": 1,
        "private_as_destination": 1,
    }
    assert dict(summary["inferences"]) == expected
    data = json.loads((out / "manifest.json").read_text())
    assert data["coverage"]["inferences_by_reason"] == expected
    assert data["options"]["roundabouts"] is False
    path = out / "inferences.parquet"
    assert lookup.map_id(path) == data["build_id"]
    assert parquet(path) == [
        {"segment_id": "both", "source": "mine", "reason": reason} for reason in sorted(expected)
    ]
    assert not list(out.glob("inferences.*.parquet"))
    assert not skipped(out)


def test_inferences_record_decisions_even_if_a_later_rule_overrides_them(project):
    out = result(
        project, road("later", LINE, ENDS, access_restrictions=[BACKWARD, deny(mode=["foot"])])
    )
    assert inferences(out, "pedestrians_exempt_from_oneway") == ["later"]
    assert modes(ways(out)[0])[1] & FOOT == 0


def test_one_way_counts_for_people_on_foot_only_on_paths(project):
    classes = ("path", "footway", "steps", "pedestrian", "residential", "cycleway")
    walk = rule("allowed", mode=["foot"])
    rows = [road(c, LINE, ENDS, cls=c, access_restrictions=[BACKWARD, walk]) for c in classes]
    both = rule("allowed", heading="backward", mode=["foot"])
    rows.append(road("both", LINE, ENDS, cls="path", access_restrictions=[BACKWARD, both]))
    got = {w["segment_id"]: modes(w)[1] & FOOT for w in ways(result(project, *rows))}
    assert got == {**dict.fromkeys(classes[:4], 0), "residential": FOOT, "cycleway": FOOT,
                   "both": FOOT}  # fmt: skip


def test_who_may_use_each_class_by_default(project):
    allowed = {
        "motorway": EVERYONE & ~(FOOT | BIKE | MOPED), "residential": EVERYONE, "track": EVERYONE,
        "footway": FOOT, "pedestrian": FOOT, "steps": FOOT | BIKE, "path": FOOT | BIKE,
        "cycleway": BIKE,
    }  # fmt: skip
    closed = ("bridleway", "unknown")
    rows = [road(cls, LINE, ENDS, cls=cls) for cls in (*allowed, *closed)]
    rows.append(road("opened", LINE, ENDS, cls="unknown", access_restrictions=[rule("allowed")]))
    out = result(project, *rows)
    got = {w["segment_id"]: modes(w)[0] for w in ways(out)}
    assert got == {**allowed, "opened": EVERYONE}
    assert skipped(out) == {(c, f"{c}: no rule says who may use it") for c in closed}


def test_crossings_are_paved_unless_tagged(project):
    gravel = [{"value": "gravel", "between": None}]
    out = result(
        project,
        road("footway", LINE, ENDS, cls="footway"),
        road("crossing", LINE, ENDS, cls="footway", subclass="crosswalk"),
        road("gravel", LINE, ENDS, cls="footway", subclass="crosswalk", road_surface=gravel),
    )
    got = {w["segment_id"]: w["surface"] for w in ways(out)}
    assert got == {"footway": "3", "crossing": "1", "gravel": "5"}


@pytest.mark.parametrize("mode, bits, use", [("foot", FOOT, "28"), ("bicycle", BIKE, "20")])
def test_use_of_ways_left_to_one_mode(project, mode, bits, use):
    only = [deny(), rule("allowed", mode=[mode])]
    rows = [road(c, LINE, ENDS, cls=c, access_restrictions=only)
            for c in ("residential", "service", "living_street", "track", "bridleway")]  # fmt: skip
    rows.append(road("alley", LINE, ENDS, cls="service", subclass="alley",
                     access_restrictions=only))  # fmt: skip
    out = result(project, *rows)
    assert {modes(w)[0] for w in ways(out)} == {bits}
    got = {w["segment_id"]: w["use"] for w in ways(out)}
    assert got == {"residential": use, "alley": use, "bridleway": use,
                   "service": "11", "living_street": "10", "track": "3"}  # fmt: skip


def test_destination_only_and_truck_routes(project):
    private = rule("allowed", recognized=["as_private"])
    trucks = rule("allowed", mode=["hgv"], using=["to_deliver"])
    out = result(
        project,
        road("private", LINE, ENDS, access_restrictions=[private]),
        road("trucks", LINE, ENDS, access_restrictions=[trucks]),
        road("farm", LINE, ENDS, access_restrictions=[rule("allowed", using=["to_farm"])]),
        road("route", LINE, ENDS, access_restrictions=[rule("designated", mode=["hgv"])]),
        road("atv", LINE, ENDS, access_restrictions=[rule("designated", mode=["motor_vehicle"])]),
        road("any", LINE, ENDS, access_restrictions=[rule("designated")]),
        road(
            "motorway",
            LINE,
            ENDS,
            cls="motorway",
            access_restrictions=[rule("designated", mode=["motor_vehicle"])],
        ),
    )
    got = {w["segment_id"]: (w["destination"], w["destination_truck"], w["truck_route"])
           for w in ways(out)}  # fmt: skip
    assert got == {
        "private": ("1", "1", "0"), "trucks": ("0", "1", "0"), "route": ("0", "0", "1"),
        "atv": ("0", "0", "0"), "any": ("0", "0", "0"), "motorway": ("0", "0", "1"),
    }  # fmt: skip


def test_private_paths_stay_closed_to_cars(project):
    private = [rule("allowed", recognized=["as_private"])]
    out = result(
        project,
        road("path", LINE, ENDS, cls="path", access_restrictions=private),
        road("closed", LINE, ENDS, cls="footway", access_restrictions=[deny(), *private]),
        road("street", LINE, ENDS, access_restrictions=[deny(), *private]),
        road("open", LINE, ENDS, cls="cycleway", access_restrictions=[rule("allowed")]),
        road("walk", LINE, ENDS, cls="path", access_restrictions=[
            rule("allowed", mode=["bicycle"], recognized=["as_private"])]),
        road("bikes", LINE, ENDS, access_restrictions=[
            rule("allowed", mode=["bicycle"], recognized=["as_private"])]),
    )  # fmt: skip
    got = {w["segment_id"]: (modes(w)[0], w["destination"]) for w in ways(out)}
    assert got == {
        "path": (FOOT | BIKE, "1"),  # as in Valhalla: only to reach a place on it
        "closed": (FOOT, "1"),
        "street": (EVERYONE, "1"),
        "open": (BIKE, "0"),
        "walk": (FOOT | BIKE, "0"),  # anyone may still walk through
        "bikes": (EVERYONE, "0"),  # cars may still drive through
    }


def test_driveways_and_parking_aisles_are_for_destinations(project):
    out = result(
        project,
        *(
            road(sub, LINE, ENDS, cls="service", subclass=sub)
            for sub in ("driveway", "parking_aisle")
        ),
        road("alley", LINE, ENDS, cls="service", subclass="alley"),
    )
    got = {w["segment_id"]: (w["destination"], w["destination_truck"]) for w in ways(out)}
    assert got == {"driveway": ("1", "1"), "parking_aisle": ("1", "1"), "alley": ("0", "0")}


def test_size_limits(project):
    def size(kind, comparison, value, unit, dimension="height", **kw):
        vehicle = [{"dimension": dimension, "comparison": comparison, "value": value, "unit": unit}]
        return rule(kind, vehicle=vehicle, **kw)

    low = size("denied", "greater_than", 12, "ft")
    heavy = size("denied", "greater_than_equal", 5, "t", "weight", mode=["hgv"])
    local = size(
        "allowed", "greater_than", 2.5, "st", "weight", mode=["hgv"], using=["at_destination"]
    )
    axles = size("denied", "greater_than", 3, None, "axle_count")
    # Too tall or too long: the conversion from OSM merges the two into one rule.
    parkway = rule(
        "denied",
        vehicle=[
            {"dimension": "height", "comparison": "greater_than", "value": 8, "unit": "ft"},
            {"dimension": "length", "comparison": "greater_than", "value": 24, "unit": "ft"},
        ],
    )
    out = result(
        project,
        # A truck route under a low bridge is still under a low bridge.
        road("low", LINE, ENDS, access_restrictions=[low, rule("designated", mode=["hgv"])]),
        road("heavy", LINE, ENDS, access_restrictions=[heavy]),
        road("local", LINE, ENDS, access_restrictions=[local]),
        road("axles", LINE, ENDS, access_restrictions=[axles]),
        road("parkway", LINE, ENDS, access_restrictions=[parkway]),
        # A pedestrian allowance cannot override a height limit for vehicles.
        road(
            "foot",
            LINE,
            ENDS,
            cls="footway",
            access_restrictions=[low, rule("allowed", mode=["foot"])],
        ),
    )
    names = {w["way_id"]: w["segment_id"] for w in ways(out)}
    assert inferences(out, "vehicle_limit_preserved") == ["low"]
    assert inferences(out, "separate_vehicle_limits") == ["parkway"]
    got = sorted((names[int(r["way_id"])], r["type"], r["value"], int(r["modes"]), r["except_destination"])
                 for r in table(out, "access"))  # fmt: skip
    assert got == [
        ("axles", "9", "3", TRUCK, "0"),
        ("heavy", "4", "499", TRUCK, "0"),
        ("local", "4", "227", TRUCK, "1"),
        ("low", "1", "366", LIMITED, "0"),
        ("parkway", "1", "244", LIMITED, "0"),
        ("parkway", "3", "732", LIMITED, "0"),
    ]


def test_time_rules(project):
    school = "Mo-Fr07:00-09:0016:00-18:00"
    out = result(
        project,
        road("closes", LINE, ENDS, access_restrictions=[rule("denied", during=school, heading="backward")]),
        road("opens", LINE, ENDS, access_restrictions=[rule("denied"), rule("allowed", during=school)]),
        road("bus", LINE, ENDS, access_restrictions=[
            rule("denied"), rule("allowed", mode=["bus"]), rule("denied", mode=["bus"], during=school)]),
    )  # fmt: skip
    names = {w["way_id"]: w["segment_id"] for w in ways(out)}
    got = [(names[int(r["way_id"])], r["type"], int(r["modes"]), r["direction"], r["during"])
           for r in table(out, "access")]  # fmt: skip
    assert sorted(got) == [
        ("bus", "7", BUS, "0", school),
        ("closes", "7", EVERYONE & ~FOOT, "2", school),
    ]
    # Valhalla ignores time rules when no time is given, so it must not open a closed road.
    assert skipped(out) == {("opens", "access rule: closed road open at certain times"),
                            ("opens", "closed to everyone")}  # fmt: skip


def limit(value, unit="km/h", between=None, **kw):
    return {"max_speed": {"value": value, "unit": unit}, "between": between,
            "when": when(**kw) if kw else None}  # fmt: skip


def test_speed_limits(project):
    out = result(
        project,
        road("mph", LINE, ENDS, speed_limits=[limit(30, "mph")]),
        road("split", LINE, ENDS, speed_limits=[limit(50, heading="forward")]),
        road("truck", LINE, ENDS, speed_limits=[limit(80), limit(60, mode=["hgv"])]),
        road("timed", LINE, ENDS, speed_limits=[limit(50), limit(30, during="07:00-09:00")]),
        road("none", LINE, ENDS),
    )
    got = {w["segment_id"]: w for w in ways(out)}
    assert (got["mph"]["speed_forward"], got["mph"]["speed_limit"]) == ("48", "48")
    assert (got["split"]["speed_forward"], got["split"]["speed_backward"]) == ("50", "0")
    assert (got["truck"]["speed"], got["truck"]["truck_forward"]) == ("80", "60")
    assert got["timed"]["speed"] == "50"
    assert (got["none"]["speed"], got["none"]["speed_forward"]) == ("35", "0")
    (timed,) = table(out, "speeds")
    assert (int(timed["way_id"]), timed["kmh"], timed["during"]) == (
        got["timed"]["way_id"], "30", "07:00-09:00")  # fmt: skip


def test_every_linear_rule_cuts_the_road(project):
    """Each property here changes half way along, and each half gets its own value."""
    half, rest = [0.0, 0.5], [0.5, 1.0]

    def names(value, between):
        return {
            "variant": "common",
            "language": None,
            "value": value,
            "between": between,
            "side": None,
        }

    cases = {
        "access_restrictions": ([rule("denied", between=half, mode=["hgv"])], "modes_forward",
                                [str(EVERYONE & ~TRUCK), str(EVERYONE)]),
        "speed_limits": ([limit(50, between=half)], "speed_forward", ["50", "0"]),
        "road_flags": ([{"values": ["is_bridge"], "between": half}], "bridge", ["1", "0"]),
        "road_surface": ([{"value": "gravel", "between": half}], "surface", ["5", "0"]),
        "subclass_rules": ([{"value": "alley", "between": half}], "use", ["5", "0"]),
        "level_rules": ([{"value": -1, "between": half}], "layer", ["-1", "0"]),
        "routes": ([{"network": "US:I", "ref": "95", "between": half}], "ref", ["I 95", ""]),
        "names": ({"primary": "A", "rules": [names("A", half), names("B", rest)]}, "name", ["A", "B"]),
    }  # fmt: skip
    out = result(project, *(road(prop, LINE, ENDS, **{prop: v}) for prop, (v, *_) in cases.items()))
    got = {}
    for w in ways(out):
        got.setdefault(w["segment_id"], []).append(w)
    for prop, (_, column, expected) in cases.items():
        assert [w[column] for w in got[prop]] == expected, prop


def test_flags(project):
    def flag(*values):
        return [{"values": list(values), "between": None}]

    out = result(
        project,
        road("tunnel", LINE, ENDS, road_flags=flag("is_tunnel", "is_indoor", "is_link")),
        road("works", LINE, ENDS, road_flags=flag("is_under_construction")),
    )
    got = {w["segment_id"]: w for w in ways(out)}
    assert [got["tunnel"][k] for k in ("tunnel", "indoor", "link", "bridge")] == [
        "1",
        "1",
        "1",
        "0",
    ]
    assert (got["works"]["use"], modes(got["works"])) == ("43", (0, 0))


def test_abandoned_roads_stay_unless_something_else_closes_them(project):
    half = [0.0, 0.5]

    def flag(between=None, *more):
        return [{"values": ["is_abandoned", *more], "between": between}]

    out = result(
        project,
        road("plain", LINE, ENDS),
        road("whole", LINE, ENDS, road_flags=flag()),
        road("part", LINE, ENDS, road_flags=flag(half)),
        road("no cars", LINE, ENDS, road_flags=flag(), access_restrictions=[deny(mode=["car"])]),
        road("works", LINE, ENDS, road_flags=flag(None, "is_under_construction")),
        road("denied", LINE, ENDS, road_flags=flag(), access_restrictions=[deny()]),
        road("half denied", LINE, ENDS, road_flags=flag(half), access_restrictions=[deny(half)]),
    )
    got = {}
    for w in ways(out):
        got.setdefault(w["segment_id"], []).append(w)
    everyone = modes(got["plain"][0])
    assert [modes(w) for w in got["whole"]] == [everyone]
    assert {modes(w) for w in got["part"]} == {everyone}
    assert not any(way_modes & CAR for w in got["no cars"] for way_modes in modes(w))
    assert [modes(w) for w in got["works"]] == [(0, 0)]
    assert "denied" not in got
    assert [(w["from_frac"], w["to_frac"]) for w in got["half denied"]] == [(0.5, 1.0)]


def test_names(project):
    def name(value, variant="common", language=None, side=None):
        return {
            "variant": variant,
            "language": language,
            "value": value,
            "between": None,
            "side": side,
        }

    names = {"primary": "Main Street", "rules": [
        name("Main Street"), name("Calle Principal", language="es"), name("Route 9", "official"),
        name("Old; Post Road", "alternate"), name("Left Street", side="left")]}  # fmt: skip
    columns = ("name", "official_name", "alt_name", "name_left", "name_right")
    (way,) = ways(result(project, road("x", LINE, ENDS, names=names)))
    assert [way[c] for c in columns] == ["Main Street", "Route 9", "", "Left Street", "Main Street"]
    (way,) = ways(
        result(project, road("x", LINE, ENDS, names=names), options="alternate_names = true")
    )
    assert way["alt_name"] == "Old;Post Road"


def test_an_alternate_name_made_primary_is_still_an_alternate(project):
    def names(*variants):
        return {"primary": "Main Street", "common": None, "rules": [
            {"variant": v, "language": None, "value": "Main Street", "between": None, "side": None}
            for v in variants]}  # fmt: skip

    rows = [road("+".join(v) or "plain", LINE, ENDS, names=names(*v))
            for v in ((), ("alternate",), ("short",), ("common", "alternate"), ("official",))]  # fmt: skip
    got = {w["segment_id"]: (w["name"], w["alt_name"]) for w in
           ways(result(project, *rows, options="alternate_names = true"))}  # fmt: skip
    assert got == {"plain": ("Main Street", ""), "alternate": ("", "Main Street"),
                   "short": ("", "Main Street"), "common+alternate": ("Main Street", ""),
                   "official": ("Main Street", "")}  # fmt: skip


def test_a_name_that_is_the_route_number_is_left_out(project):
    route = [{"network": "US:AL", "ref": "181", "wikidata": None, "between": None}]
    named = {n: {"primary": n, "common": None, "rules": None}
             for n in ("AL 181", "AL 181;Main Street", "AL 18")}  # fmt: skip
    rows = [road(n, LINE, ENDS, names=v, routes=route) for n, v in named.items()]
    rows.append(road("no route", LINE, ENDS, names=named["AL 181"]))
    got = {w["segment_id"]: (w["name"], w["ref"]) for w in ways(result(project, *rows))}
    assert got == {"AL 181": ("", "AL 181"), "AL 181;Main Street": ("Main Street", "AL 181"),
                   "AL 18": ("AL 18", "AL 181"), "no route": ("AL 181", "")}  # fmt: skip


@pytest.mark.parametrize(
    "network, ref, expected",
    [("US:I", "95", "I 95"), ("US:US", "1", "US 1"), ("US:MA", "2A", "MA 2A"), ("US:MA", None, ""),
     ("US:MO:Supplemental", "B", "MO B"), ("de:national", "B 2", "B 2"), (None, "A1", "A1"),
     ("MX:MX", "2D", "MEX 2D"), ("MX:MEX", "15", "MEX 15"), ("MX:CHIH", "7", "CHIH 7"), ("MX:MX", "MEX 49D", "MEX 49D"),
     ("MX:NL:Monterrey", "1", "1"), ("CA:BC", "97C", "BC 97C"), ("CA:NB:tertiary", "105", "NB 105"),
     ("CA:MB:PTH", "75", "PTH 75"), ("CA:MB:PR", "204", "PR 204"), ("CA:MB", "1", "1"),
     ("CA:ON:primary", "401", "401"), ("CA:QC:A", "20", "20"),
     # A state's own networks get the state's letters, or those OSM has there.
     ("US:US:Business", "20", "US 20 Business"), ("US:VA:Secondary", "725", "SR 725"),
     ("US:TX:Loop", "360", "Loop 360"), ("US:TX:FM", "1378", "FM 1378"), ("US:TX:FM:Spur", "121", "FM 121 Spur"),
     ("US:TX:Park", "8", "PR 8"), ("US:VT:Town", "117", "VT 117"), ("US:BIA", "7", "BIA 7"),
     ("US:PR:tertiary", "570", "PR 570"), ("US:PR:primary_urban", "2", "PR 2"), ("US:MD:Former", "351", "MD 351"),
     ("US:NM:old", "327", "NM 327"), ("US:IA:Detour", "27", "IA 27"),
     ("US:TX", "71", "TX 71"), ("US:TX:Toll", "45", "TX 45 Toll"), ("US:TX:RM", "2222", "RM 2222"), ("US:VA", "7", "VA 7"),
     ("US:OH", "4", "SR 4"), ("US:FL:Toll", "528", "SR 528 Toll"), ("US:WA:Spur", "20", "SR 20 Spur"), ("US:MI", "22", "M 22"),
     ("US:NE", "2", "N-2"), ("US:UT", "276", "SR 276"), ("US:UT:FA", "1364", "FA 1364"), ("US:NE:Link", "17B", "L-17B"), ("US:TN", "840", "TN 840"), ("US:TN:secondary", "96", "SR 96"),
     ("US:US:Historic", "66", "US 66 Hist"), ("US:USFS:minor", "672", "FR 672"), ("US:NFSR:Klamath:NF", "12", "NF 12"),
     # A county's don't: they are written as OSM writes them.
     ("US:MN:Itasca:CSAH", "7", "CR 7"), ("US:MN:Aitkin:CR", "54", "CR 54"), ("US:NY:Saint_Lawrence", "27", "CR 27"),
     ("US:FL:CR", "210", "CR 210"), ("US:FL:CR:Alternate", "210", "CR 210 Alternate"), ("US:OH:LUC", "21", "CR 21"),
     ("US:WY:Park", "8", "CR 8"), ("US:WV:County", "9/57", "CR 9/57"), ("US:IA:CR", "G28", "CR G28"),
     ("US:OK:Washita", "E1234", "CR E1234"), ("US:GA:Paulding", "CR 2360", "CR 2360"),
     ("US:CA:CR", "CR A9", "CR A9"), ("US:GA:Pickens", "Cr 203", "CR 203"),
     ("US:CO:Saguache", "NN14", "CR NN14"), ("US:NJ:Essex:Spur", "577", "CR 577 Spur"), ("US:WI:Dodge", "CTH B", "CTH B"), ("US:WI:Dane", "ZZ", "CTH ZZ"),
     ("US:WI:Dane", "Z", "CTH Z"), ("US:LA:Natchitoches", "439", "PR 439"),
     # Where the letters aren't clear, the number stands alone.
     ("US:MI:CR", "F97", "F97"), ("US:MI:Delta", "535", "535"), ("US:IL:McHenry", "A15", "A15"), ("US:SC:York", "S-46-159", "S-46-159"),
     ("US:FL:CR", "Old 50", "CR Old 50"), ("US:OH:GAL:Green", "21", "21")],
)  # fmt: skip
def test_route_numbers(project, network, ref, expected):
    routes = [{"network": network, "ref": ref, "between": None}]
    (way,) = ways(result(project, road("x", LINE, ENDS, routes=routes)))
    assert way["ref"] == expected


def test_several_route_numbers_on_a_road(project):
    routes = [{"network": n, "ref": r, "between": None}
              for n, r in (("US:MN", "7"), ("US:MN:Itasca:CSAH", "7"), ("US:US", "2"), ("US:MN:Itasca:CSAH", "7"))]  # fmt: skip
    (way,) = ways(result(project, road("x", LINE, ENDS, routes=routes)))
    assert way["ref"] == "US 2;MN 7;CR 7"


@pytest.mark.parametrize(
    "routes, expected",
    [([("US:CR", "9"), ("US:GA", "38"), ("US:US", "84"), ("US:I", "16"), ("US:GA", "4")], "I 16;US 84;GA 4;GA 38;CR 9"),
     ([("US:US", "191"), ("US:US", "50")], "US 50;US 191"),
     ([("US:US:Historic", "66"), ("US:KY", "AA"), ("US:KY", "9")], "KY 9;AA;US 66 Hist"),
     # Decimal digits sort numerically. Keep the original script in each label.
     ([("US:US", "10"), ("US:US", "２"), ("US:US", "٠٣"), ("US:US", "¹"), ("US:US", "Ⅳ")],
      "US ２;US ٠٣;US 10;US ¹;Ⅳ"),
     # Elsewhere they stay as they come.
     ([("e-road", "E 60"), ("ch:motorway", "A1")], "E 60;A1"),
     ([("MX:MX", "45"), ("US:US", "2")], "MEX 45;US 2")],
)  # fmt: skip
def test_the_order_of_route_numbers(project, routes, expected):
    routes = [{"network": n, "ref": r, "between": None} for n, r in routes]
    (way,) = ways(result(project, road("x", LINE, ENDS, routes=routes)))
    assert way["ref"] == expected


def test_repeated_vertex_and_close_speed_boundaries_share_a_connector(project):
    # All three fractions fall within a centimetre of the same vertex.
    street = road(
        "r",
        [(11, 0), (11.005, 0), (11.005, 0), (11.010, 0)],
        [("u", 0), ("v", 0.500001), ("w", 1)],
        speed_limits=[limit(50, between=[0, 0.499999]), limit(60, between=[0.500002, 1])],
    )
    out = result(project, street)
    left, right = parquet(out / "ways.0000.parquet")
    assert (left["speed_limit"], right["speed_limit"]) == (50, 60)
    assert left["to_frac"] == right["from_frac"] == pytest.approx(0.5)
    nodes = parquet(out / "waynodes.0000.parquet")
    junction = [n for n in nodes if n["lon"] == 11.005 and n["intersection"]]
    assert [n["way_id"] for n in junction] == [left["way_id"], right["way_id"]]
    assert junction[0]["node_id"] == junction[1]["node_id"]


def test_ferries(project):
    ferry = road("ferry", LINE, ENDS, subtype="water", cls=None)
    (way,) = ways(result(project, ferry))
    assert (way["ferry"], way["use"], modes(way)) == ("1", "41", (FOOT | BIKE, FOOT | BIKE))
    (way,) = ways(result(project, ferry, options="cars_on_ferries = true"))
    assert modes(way) == (EVERYONE, EVERYONE)


def ban(*sequence, final="forward", **kw):
    steps = [{"connector_id": c, "segment_id": s} for c, s in sequence]
    return {"sequence": steps, "final_heading": final, "between": None,
            "when": when(**{"heading": "forward", **kw})}  # fmt: skip


def test_turn_restrictions(project):
    out = result(
        project,
        road("in", LINE, ENDS, prohibited_transitions=[
            ban(("b", "out")),
            ban(("b", "out"), mode=["hgv"], during="07:00-09:00"),
            ban(("b", "out"), ("c", "far")),
            ban(("b", "gone"))]),
        # A connector in the middle, so going through this road takes two ways.
        road("out", [(0.002, 0), (0.002, 0.001)], [("b", 0.0), ("m", 0.5), ("c", 1.0)]),
        road("far", [(0.002, 0.001), (0.003, 0.001)], [("c", 0.0), ("z", 1.0)]),
    )  # fmt: skip
    by = {}
    for w in ways(out):
        by.setdefault(w["segment_id"], []).append(str(w["way_id"]))
    (start,), (first, second), (far,) = by["in"], by["out"], by["far"]
    rows = [list(r.values()) for r in table(out, "restrictions")]
    assert rows == [
        [start, ends(out)[int(start)][1], "", first, str(TURNING), ""],
        [start, "0", first, first, str(TRUCK), "07:00-09:00"],
        [start, "0", f"{first},{second}", far, str(TURNING), ""],
    ]
    assert skipped(out) == {("in", "turn restriction: segment not in the data")}


def test_signs(project):
    labels = [{"value": "Boston", "type": "unknown"}, {"value": "I 95 North", "type": "route_ref"},
              {"value": "MA 2", "type": "toward_route_ref"}, {"value": "Elm St", "type": "street"}]  # fmt: skip

    def sign(to, connector, symbols=None):
        return {"labels": labels, "symbols": symbols, "from_connector_id": "a", "to_segment_id": to,
                "to_connector_id": connector, "final_heading": "forward"}  # fmt: skip

    out = result(
        project,
        road("main", LINE, ENDS, destinations=[sign("ramp", "b"), sign("ramp", "c"),
                                               sign("street", "b", ["hospital"])]),
        road("ramp", LINE, [("b", 0.0), ("c", 1.0)], access_restrictions=[BACKWARD]),
        road("street", LINE, [("b", 0.0), ("d", 1.0)]),
    )  # fmt: skip
    names = {str(w["way_id"]): w["segment_id"] for w in ways(out)}
    got = {names[r.pop("way_id")]: list(r.values()) for r in table(out, "signs")}
    assert got == {
        "ramp": ["", "I 95 North", "MA 2", "Elm St", "Boston", ""],
        "street": ["", "", "", "", "Boston;I 95 North;MA 2;Elm St", ""],
    }
    assert skipped(out) == {("main", "sign: symbols"),
                            ("main", "sign: repeated where the turn it describes is impossible")}  # fmt: skip


def test_batches_in_parallel_give_the_same_network(project, monkeypatch):
    coords = [(i / 1000, 0) for i in range(8)]
    rows = [
        road(f"s{i}", coords[i : i + 2], [(f"c{i}", 0.0), (f"c{i + 1}", 1.0)]) for i in range(7)
    ]
    rows[0]["prohibited_transitions"] = [ban(("c1", "s1"), ("c2", "s2"), ("c3", "s3"))]
    whole = result(project, *rows)
    restrictions = len(table(whole, "restrictions"))
    monkeypatch.setattr("overture_valhalla.loader.PART", 2)
    split = result(project, *rows)
    assert len(list(split.glob("ways.*.parquet"))) == 4

    def by_segment(out):  # a connector's node id is the same however the work is split
        return {w["segment_id"]: ends(out)[int(w["way_id"])] for w in ways(out)}

    assert by_segment(split) == by_segment(whole)
    assert sorted(by_segment(split)) == [f"s{i}" for i in range(7)]
    assert len(table(split, "restrictions")) == restrictions == 1


def test_names_cannot_break_the_files(project):
    out = result(project, road("x", LINE, ENDS, names={"primary": 'A\t"B'}))
    assert ways(out)[0]["name"] == 'A "B'


def test_rail_is_left_out(project):
    out = result(
        project, road("rail", LINE, [], subtype="rail", cls="subway"), road("x", LINE, ENDS)
    )
    assert [w["segment_id"] for w in ways(out)] == ["x"]
    assert skipped(out) == {("rail", "rail segment")}


@pytest.mark.parametrize(
    "rows, message",
    [
        ([road("x", LINE, [])], "1 segment(s) without connectors"),
        ([road("x", LINE, [("a", 0.0), ("b", 120.0)])], "no `at` between 0 and 1"),
        ([road("x", LINE, [("a", None)])], "no `at` between 0 and 1"),
        ([road("x", LINE, ENDS, cls="boulevard")], "1 road(s) without a class from the schema"),
        ([road("x", LINE, ENDS, subtype="air")], "subtype other than road, water or rail"),
        ([road("x", LINE, ENDS), road("x", LINE, ENDS)], "1 duplicate id(s)"),
        ([road("x", [(500000, 4600000), (500100, 4600000)], ENDS)], "outside longitude/latitude"),
    ],
)
def test_bad_input_fails_before_writing(project, rows, message):
    cfg, out = project(mine=rows)
    with pytest.raises(SchemaError) as err:
        build(cfg, out)
    assert message in str(err.value) and "mine:" in str(err.value)
    assert not out.exists()


def test_missing_required_column(project, tmp_path):
    cfg, out = project(mine=[road("x", LINE, ENDS)])
    cfg.write_text(cfg.read_text().replace('path = "mine.parquet"', "query = \"SELECT 'x' AS id, "
                   "'service' AS class, ST_GeomFromText('LINESTRING(0 0, 1 1)') AS geometry\""))  # fmt: skip
    with pytest.raises(SchemaError, match="missing required column.*connectors"):
        build(cfg, out)


def test_driving_side_must_be_chosen(project):
    cfg, out = project(side="", mine=[road("x", LINE, ENDS)])
    with pytest.raises(SchemaError, match="driving_side"):
        build(cfg, out)


def test_points_sit_on_the_vertex_at_the_same_spot(project):
    road_ = road("r", LINE, ENDS)
    on, off = point("stop", (0.001, 0), direction="backward"), point("stop", (0.0015, 0))
    out = result(project, road_, points=[on, off])
    (found,) = table(out, "points")
    middle = next(n for n in table(out, "waynodes") if n["shape_index"] == "1")
    assert found["node_id"] == middle["node_id"]
    assert (found["control"], found["forward"], found["backward"]) == ("2", "0", "1")
    assert len(ways(out)) == 1


def _exits(project, *rows, **tags):
    """Exit number of each segment at a junction at (0.002, 0), reached from the west."""
    rows = [road("in", [(0, 0), (0.002, 0)], [("a", 0.0), ("j", 1.0)], cls="motorway",
                 access_restrictions=[BACKWARD]), *rows]  # fmt: skip
    out = result(project, *rows, points=[point("motorway_junction", (0.002, 0), **tags)])
    names = {str(w["way_id"]): (w["segment_id"], w["from_frac"]) for w in ways(out)}
    return {names[r["way_id"]]: r["number"] for r in table(out, "signs")}, out


def _branch(id, y, link=True, **kw):
    kw = {"access_restrictions": [BACKWARD], **kw}
    return road(id, [(0.002, 0), (0.003, y), (0.004, y)], [("j", 0.0), (f"{id}-end", 1.0)],
                cls="motorway", **({"subclass": "link"} if link else {}), **kw)  # fmt: skip


def test_left_and_right_exits_get_their_own_numbers(project):
    tags = {"ref": "1A-B", "ref__left": "1B", "ref__right": "1A;1C"}
    roads = _branch("right", -0.0002), _branch("on", 0, link=False), _branch("left", 0.0002)
    found, out = _exits(project, *roads, **tags)
    assert found == {("left", 0.0): "1B", ("right", 0.0): "1A;1C"}
    assert {p["exit_number"] for p in table(out, "points")} == {"1A-B"}
    assert inferences(out, "exit_number_from_bearing") == ["left", "right"]
    # Both ramps on one side of the road that carries on.
    found, _ = _exits(project, _branch("on", 0.0003, link=False), *roads[::2], **tags)
    assert found == {("left", 0.0): "1B", ("right", 0.0): "1A;1C"}


def test_one_sided_exit_numbers(project):
    roads = _branch("right", -0.0002), _branch("left", 0.0002)
    assert _exits(project, *roads, ref="5", ref__left="4")[0] == {("left", 0.0): "4"}
    assert _exits(project, *roads, ref="5")[0] == {}
    # A road's name is not a number.
    named = _exits(project, *roads, ref="5", ref__left="I 93 North;I 93 South", ref__right="5")
    assert named[0] == {("right", 0.0): "5"}
    # With one way out there is no left or right.
    assert _exits(project, roads[0], ref="5", ref__left="4")[0] == {}


@pytest.mark.parametrize("text, numbers", [
    ("29 B", "29 B"), ("29B;30", "29B;30"), ("14A-C", "14A-C"), ("38B–C", "38B–C"), ("B", "B"),
    ("B1", "B1"), ("Boston", ""), ("I 93 North;4", "4"), ("MA 18", ""), ("M6 W", ""), (None, ""),
])  # fmt: skip
def test_what_is_an_exit_number(project, text, numbers):
    roads = _branch("right", -0.0002), _branch("left", 0.0002)
    exits, _ = _exits(project, *roads, ref__left=text)
    assert exits.get(("left", 0.0), "") == numbers


@pytest.mark.parametrize("first", ["east", "west"])
def test_exit_numbers_on_a_two_way_road_are_for_those_who_turn_least(project, first):
    # Both ramps lead on for traffic from the west, and back for traffic from the east. Its half of
    # the road may come first or last in the data.
    halves = {
        "west": road("west", [(0, 0), (0.002, 0)], [("a", 0.0), ("j", 1.0)], cls="trunk"),
        "east": road("east", [(0.002, 0), (0.004, 0)], [("j", 0.0), ("b", 1.0)], cls="trunk"),
    }
    halves = [halves.pop(first), *halves.values()]
    junction = point("motorway_junction", (0.002, 0), ref__left="1L", ref__right="1R")

    def numbers(east):  # how far east each ramp gets in its first 100 m north or south
        ramps = [road(side, [(0.002, 0), (0.002 + east, y)], [("j", 0.0), (side, 1.0)], cls="trunk",
                      subclass="link", access_restrictions=[BACKWARD])
                 for side, y in (("left", 0.001), ("right", -0.001))]  # fmt: skip
        out = result(project, *halves, *ramps, points=[junction])
        name = {str(w["way_id"]): w["segment_id"] for w in ways(out)}
        return {name[r["way_id"]]: r["number"] for r in table(out, "signs")}

    assert numbers(0.0003) == {"left": "1L", "right": "1R"}
    assert numbers(-0.0003) == {"left": "1R", "right": "1L"}
    # Straight across the road: nobody can tell whose exits they are.
    assert numbers(0.0) == {}


def test_a_two_way_ramp_gets_no_number(project):
    # Valhalla would show it to traffic coming off the ramp as well.
    roads = _branch("right", -0.0002), _branch("left", 0.0002, access_restrictions=None)
    found, _ = _exits(project, *roads, ref__left="4", ref__right="5")
    assert found == {("right", 0.0): "5"}


def test_left_and_right_are_told_where_the_exits_have_parted(project):
    # The left exit sets out a little to the right of the other, crosses over within 30 m, and crosses
    # back much further on.
    def ramp(id, first, then):
        return road(id, [(0.002, 0), (0.00205, first), (0.0024, then), (0.004, -4 * then)],
                    [("j", 0.0), (f"{id}-end", 1.0)], cls="motorway", subclass="link",
                    access_restrictions=[BACKWARD])  # fmt: skip

    roads = ramp("left", -0.00001, 0.0001), ramp("right", 0.00001, -0.0001)
    found, _ = _exits(project, *roads, ref__left="4", ref__right="5")
    assert found == {("left", 0.0): "4", ("right", 0.0): "5"}


def test_the_way_back_is_not_an_exit(project):
    # A slip road that doubles back is the other half of the road, not the exit furthest right.
    back = road("back", [(0.002, 0), (0.0, -0.0004)], [("j", 0.0), ("back-end", 1.0)],
                cls="motorway", subclass="link", access_restrictions=[BACKWARD])  # fmt: skip
    roads = _branch("right", -0.0002), _branch("left", 0.0002), back
    found, _ = _exits(project, *roads, ref__left="4", ref__right="5")
    assert found == {("left", 0.0): "4", ("right", 0.0): "5"}


def test_an_exit_number_stays_at_its_junction(project):
    # `through` arrives, passes the junction and carries on past c. Drawn either way.
    line, at = [(0, 0), (0.002, 0), (0.003, 0), (0.004, 0)], [0.0, 0.5, 0.75, 1.0]
    for drawn in (1, -1):
        connectors = [(c, a if drawn > 0 else 1 - a) for c, a in zip("ajcd", at)][::drawn]
        heading = "backward" if drawn > 0 else "forward"
        through = road("through", line[::drawn], connectors, cls="motorway", subclass="link",
                       access_restrictions=[deny(heading=heading)])  # fmt: skip
        tags = {"ref__left": "4", "ref__right": "5"}
        points = [point("motorway_junction", (0.002, 0), **tags)]
        out = result(project, through, _branch("left", 0.0002), points=points)
        way = {str(w["way_id"]): (w["segment_id"], w["from_frac"], w["to_frac"]) for w in ways(out)}
        piece = (0.5, 0.75) if drawn > 0 else (0.25, 0.5)
        assert {r["number"]: way[r["way_id"]] for r in table(out, "signs")} == {
            "4": ("left", 0.0, 1.0),
            "5": ("through", *map(pytest.approx, piece)),
        }


def test_a_barrier_cuts_the_road(project):
    out = result(project, road("r", LINE, ENDS), points=[point("gate", LINE[1])])
    assert (len(ways(out)), len(edges(out))) == (1, 2)


def test_pieces_join_only_where_alike(project):
    # A name in another language changes nothing Valhalla reads, so it leaves no node behind.
    french = {"primary": "Main", "rules": [{
        "variant": "common", "language": "fr", "value": "Principale", "between": [0.2, 0.4],
        "side": None, "perspectives": None}]}  # fmt: skip
    out = result(project, road("x", LINE, [*ENDS, ("m", 0.5)], names=french,
                               speed_limits=[limit(30, between=[0.0, 0.5])]))  # fmt: skip
    assert [(w["from_frac"], w["to_frac"], w["speed_forward"]) for w in ways(out)] == [
        (0.0, 0.5, "30"), (0.5, 1.0, "0")]  # fmt: skip
    assert len(edges(out)) == 2


def test_later_source_replaces_a_point(project):
    out = result(
        project, road("r", LINE, ENDS),
        a=[point("bollard", LINE[1])], b=[point("gate", LINE[1], access="no")],
    )  # fmt: skip
    (found,) = table(out, "points")
    assert (int(found["type"]), int(found["access"])) == (GATE, 0)


@pytest.mark.parametrize("kind, tags, node_type, access", [
    ("gate", {}, GATE, ALL),
    ("gate", {"access": "no", "foot": "yes"}, GATE, FOOT | WHEELCHAIR),
    ("gate", {"motor_vehicle": "no"}, GATE, FOOT | BIKE | 256 | 16),
    ("bollard", {}, BOLLARD, FOOT | BIKE | 256),
    ("bollard", {"bus": "yes"}, BOLLARD, FOOT | BIKE | 256 | BUS),
    ("bollard", {"access": "yes"}, BOLLARD, ALL),
    ("jersey_barrier", {"access": "yes"}, 0, 0),
    ("bollard", {"bollard": "rising"}, GATE, ALL),
    ("barrier", {"barrier": "yes"}, GATE, ALL),
    ("barrier", {"barrier": "yes", "access": "no"}, GATE, 0),
    ("barrier", {"barrier": "bar"}, BOLLARD, FOOT | BIKE | 256),
    ("barrier", {"barrier": "fence"}, 0, 0),
])  # fmt: skip
def test_who_may_pass_a_barrier(project, kind, tags, node_type, access):
    out = result(project, road("r", LINE, ENDS), points=[point(kind, LINE[1], **tags)])
    (found,) = parquet(out / "points.0000.parquet")
    assert (found["type"], found["access"]) == (node_type, access)
    assert len(edges(out)) == 2


@pytest.mark.parametrize("tags", [{"barrier": "log"}, {}])
def test_barriers_valhalla_does_not_know_are_passed_over(project, tags):
    out = result(project, road("r", LINE, ENDS), points=[point("barrier", LINE[1], **tags)])
    assert not table(out, "points")
    assert len(edges(out)) == 1


# Segment 6910f4a7-46ca-4981-81f9-c34306f6e047 of release 2026-11-18.0 (from OpenStreetMap, ODbL)
BENT = [
    (-72.6775267, 41.6585525), (-72.6774994, 41.6584497), (-72.6774704, 41.6583412),
    (-72.6774354, 41.6582193), (-72.6773392, 41.6577476), (-72.6773361, 41.6577062),
    (-72.6772982, 41.6575196), (-72.6772506, 41.6572927), (-72.6771713, 41.6569145),
    (-72.6771648, 41.6568676), (-72.6771622, 41.6568101), (-72.6771661, 41.6567613),
    (-72.6771948, 41.6567095), (-72.6772432, 41.6566637), (-72.6773078, 41.6566318),
    (-72.6773124, 41.6566295), (-72.6774704, 41.6565876), (-72.6775631, 41.6565585),
    (-72.677665, 41.6565456), (-72.6777212, 41.6565485), (-72.6778087, 41.65657), (-72.6779346, 41.6566054), (-72.6780688, 41.6566435), (-72.6784918, 41.6567661), (-72.6786669, 41.6568195), (-72.6787022, 41.6568308), (-72.6788147, 41.6568633), (-72.6789588, 41.6569069),
]  # fmt: skip


def test_connectors_land_on_their_vertex(project):
    """Overture measures `at` on the WGS84 ellipsoid. On a sphere this one is 24 cm off."""
    connectors = [("a", 0.0), ("m", 0.600747682), ("b", 1.0)]
    out = result(project, road("r", BENT, connectors), points=[point("gate", BENT[14])])
    joined = [n for n in table(out, "waynodes") if n["intersection"] == "1"]
    assert len(joined) == 3
    assert [p["node_id"] for p in table(out, "points")] == [joined[1]["node_id"]]


def test_null_control_tag_and_absent_control_tag(project):
    # With only a compass bearing the converter looks for an explicit control key.
    street = road("r", [(0, 0), (0.001, 0), (0.002, 0), (0.003, 0)], ENDS)
    controls = [
        point("stop", (0.001, 0), direction="90", stop=None),
        point("stop", (0.002, 0), direction="90"),
    ]
    out = result(project, street, points=controls)
    (control,) = parquet(out / "points.0000.parquet")
    nodes = parquet(out / "waynodes.0000.parquet")
    assert [n["lon"] for n in nodes if n["node_id"] == control["node_id"]] == [0.001]
    assert control["control"] == 2


def test_signs_that_face_a_compass_direction_are_ignored(project):
    controls = [
        point("stop", LINE[0], highway="stop", direction="NE"),
        point("traffic_signals", LINE[1], traffic_signals__direction="forward"),
        point("motorway_junction", LINE[2], ref="11"),
    ]
    out = result(project, road("r", LINE, ENDS), points=controls)
    signal, junction = parquet(out / "points.0000.parquet")
    assert signal["control"] == 1 and signal["forward"]
    assert junction["type"] == MOTORWAY_JUNCTION and junction["exit_number"] == "11"


def _joins(out):
    """Pairs of segments that share a node in the output."""
    segment = {str(r["way_id"]): r["segment_id"] for r in parquet(out / "way_map.parquet")}
    at: dict[str, set[str]] = {}
    for n in table(out, "waynodes"):
        at.setdefault(n["node_id"], set()).add(segment[n["way_id"]])
    return {tuple(sorted(s)) for s in at.values() if len(s) > 1}


def _make(cfg, *names):
    text = cfg.read_text()
    for name in names:
        text = text.replace(f'name = "{name}"\n', f'name = "{name}"\nmake_connectors = true\n')
    cfg.write_text(text)


def test_connectors_are_made_where_roads_share_a_point(project):
    def plain(id, coords):
        return {k: v for k, v in road(id, coords, []).items() if k != "connectors"}

    mine = [
        plain("main", [(0, 0), (0.001, 0), (0.002, 0)]),
        plain("side", [(0.001, 0), (0.001, 0.001)]),  # ends on the middle of main
        plain("bridge", [(0.0015, -0.001), (0.0015, 0.001)]),  # crosses main, no shared point
        plain("on", [(0.002, 0), (0.003, 0)]),  # continues main
    ]
    cfg, out = project(mine=mine)
    _make(cfg, "mine")
    summary = build(cfg, out)
    assert _joins(out) == {("main", "side"), ("main", "on")}
    assert summary["connectors made for mine"] == 7  # 5 on main, side and on; 2 on bridge


def test_made_connectors_join_an_earlier_source(project):
    def plain(id, coords):
        return {k: v for k, v in road(id, coords, []).items() if k != "connectors"}

    theirs = [road("t", [(0, 0), (0.001, 0), (0.002, 0)], [("x", 0.0), ("y", 0.5), ("z", 1.0)]),
              road("u", [(0, 0.002), (0.001, 0.002), (0.002, 0.002)], [("p", 0.0), ("q", 1.0)])]  # fmt: skip
    mine = [plain("m", [(0.001, 0), (0.001, 0.001)]),  # ends on connector y
            plain("n", [(0.001, 0.001), (0.001, 0.002)])]  # ends on u between its connectors  # fmt: skip
    cfg, out = project(theirs=theirs, mine=mine)
    _make(cfg, "mine")
    summary = build(cfg, out)
    assert _joins(out) == {("m", "t"), ("m", "n")}
    assert summary["  joined to an earlier source's connector"] == 1
    assert summary["  touching an earlier source's road between its connectors"] == 1


def test_sql_and_rust_measure_alike(project):
    # The level change snaps to vertex 14. Check its actual fractional distance,
    # including the extra precision that the rounded input does not provide.
    levels = [{"value": -1, "between": [0.0, 0.600747682]}]
    out = result(project, road("bent", BENT, ENDS, level_rules=levels))
    left, right = parquet(out / "ways.0000.parquet")
    with duckdb.connect() as con:
        con.execute(inputs._METRES)
        steps = [
            con.execute("SELECT metres(?, ?, ?, ?)", [*a, *b]).fetchone()[0]
            for a, b in pairwise(BENT)
        ]
    assert left["to_frac"] == right["from_frac"]
    assert left["to_frac"] == pytest.approx(sum(steps[:14]) / sum(steps), rel=1e-10)


def test_make_connectors_must_be_true_or_false(project):
    cfg, out = project(mine=[road("a", [(0, 0), (0.001, 0)], [("a", 0.0), ("b", 1.0)])])
    cfg.write_text(
        cfg.read_text().replace('name = "mine"\n', 'name = "mine"\nmake_connectors = "yes"\n')
    )
    with pytest.raises(SchemaError, match="make_connectors"):
        build(cfg, out)


def _ring(clockwise=False, square=False, ring_cls="primary", joining=None):
    """A one-way loop of four segments around (0, 0), 40 m across, and three roads that join it."""
    corners = [(0.0002, 0), (0, 0.0002), (-0.0002, 0), (0, -0.0002)]
    if square:
        corners = [(0.0002, -0.0002), (0.0002, 0.0002), (-0.0002, 0.0002), (-0.0002, -0.0002)]
    rows = []
    for i in range(4):
        a, b = i * math.pi / 2, (i + 1) * math.pi / 2
        if square:
            line = [corners[i], corners[(i + 1) % 4]]
        else:
            line = [(0.0002 * math.cos(a + (b - a) * k / 6), 0.0002 * math.sin(a + (b - a) * k / 6))
                    for k in range(7)]  # fmt: skip
        ends = [(f"c{i}", 0.0), (f"c{(i + 1) % 4}", 1.0)]
        rows.append(road(f"ring{i}", line, ends, cls=ring_cls, access_restrictions=[
            rule("denied", heading="forward" if clockwise else "backward")]))  # fmt: skip
    for i in range(3):
        x, y = corners[i]
        rows.append(
            road(
                f"in{i}",
                [(x, y), (x * 3, y * 3)],
                [(f"c{i}", 0.0), (f"far{i}", 1.0)],
                **({"cls": "service", "subclass": joining} if joining else {}),
            )
        )
    return rows


@pytest.mark.parametrize("side, clockwise, square, kind, found", [
    ("right", False, False, {}, True),
    ("right", True, False, {}, False),  # the wrong way round where traffic drives on the right
    ("left", True, False, {}, True),
    ("right", False, True, {}, False),  # a block of one-way streets
    ("right", False, False, {"ring_cls": "service"}, False),  # a drive round a building
    ("right", False, False, {"joining": "driveway"}, False),  # a loop of houses
])  # fmt: skip
def test_roundabouts_are_found(project, side, clockwise, square, kind, found):
    cfg, out = project(
        side=side, options="infer_roundabouts = true", mine=_ring(clockwise, square, **kind)
    )
    summary = build(cfg, out)
    marked = {w["segment_id"] for w in ways(out) if w["roundabout"] == "1"}
    assert marked == ({f"ring{i}" for i in range(4)} if found else set())
    assert summary["segments found to be roundabouts"] == len(marked)
    assert summary["infer_roundabouts"] is True
    assert set(inferences(out, "roundabout_from_geometry")) == marked


def test_quoted_false_cannot_enable_roundabouts(project):
    cfg, out = project(options='infer_roundabouts = "false"', mine=_ring())
    with pytest.raises(SchemaError, match="infer_roundabouts"):
        build(cfg, out)


@pytest.mark.parametrize("options", ["", "infer_roundabouts = false"])
def test_finding_roundabouts_is_opt_in(project, options, monkeypatch):
    cfg, out = project(options=options, mine=_ring())
    monkeypatch.setattr(loader.roundabouts, "find", lambda *_: pytest.fail("ran detector"))
    summary = build(cfg, out)
    assert summary["infer_roundabouts"] is False
    assert "roundabout_from_geometry" not in dict(summary["inferences"])
    assert {w["roundabout"] for w in ways(out)} == {"0"}


def test_connectors_that_hash_the_same_are_hashed_again(project, monkeypatch):
    monkeypatch.setattr(loader, "CONNECTOR_NODES", 4)  # 4 connectors in 4 ids: most seeds collide
    out = result(
        project,
        road("ground", LINE, ENDS),
        road("bridge", [(0.001, -0.001), (0.001, 0), (0.001, 0.001)], [("c", 0.0), ("d", 1.0)]),
    )
    ids = {n["node_id"] for n in table(out, "waynodes") if n["intersection"] == "1"}
    assert sorted(int(i) for i in ids) == [1, 2, 3, 4]


def test_connectors_that_cannot_have_their_own_ids_stop_the_build(project, monkeypatch):
    monkeypatch.setattr(loader, "CONNECTOR_NODES", 1)
    with pytest.raises(RuntimeError, match="same node id"):
        result(project, road("ground", LINE, ENDS))


def test_tied_points_keep_explicit_access_regardless_of_input_order(project):
    a = point("gate", LINE[1], access="destination")
    b = point("gate", LINE[1])
    for pair in ([a, b], [b, a]):
        cfg, out = project(mine=[road("r", LINE, ENDS)], points=pair)
        assert build(cfg, out)["locations with tied infrastructure points"] == 1
        (gate,) = table(out, "points")
        assert gate["private"] == gate["tagged_access"] == "1"


def test_tied_points_without_ids_choose_the_same_tags(project):
    a = point("gate", LINE[1], access="no")
    b = point("gate", LINE[1], access="yes")
    seen = []
    for pair in ([a, b], [b, a]):
        out = result(project, road("r", LINE, ENDS), points=pair)
        seen.append(table(out, "points"))
    assert seen[0] == seen[1]


def test_empty_identifier_fails_before_publication(project):
    cfg, out = project(mine=[road("", LINE, ENDS)])
    with pytest.raises(SchemaError, match="without an id"):
        build(cfg, out)
    assert not out.exists()


def test_lookup_and_skip_reports_preserve_strings_and_use_zstd(project):
    sid = "01\tvia\nβ"
    cfg, out = project(mine=[road(sid, LINE, [*ENDS, ("also", 0.0)])])
    cfg.write_text(cfg.read_text().replace('name = "mine"', 'name = "a\\tb"'))
    build(cfg, out)
    for name in ("way_map", "skipped"):
        path = out / f"{name}.parquet"
        (row,) = parquet(path)
        assert (row["segment_id"], row["source"]) == (sid, "a\tb")
        assert duckdb.execute(
            "SELECT DISTINCT compression FROM parquet_metadata(?)", [str(path)]
        ).fetchall() == [("ZSTD",)]
        assert not list(out.glob(f"{name}.*.parquet"))
    assert lookup.map_id(out / "skipped.parquet") == lookup.map_id(out / "way_map.parquet")


def test_tie_counts_and_access_survive_file_and_worker_changes(project, tmp_path, monkeypatch):
    a, b, c = LINE
    gates = [
        point("gate", a, access="yes"),
        point("gate", b, access="no", foot="yes"),
        point("gate", c),
        point("gate", a, access="no"),
        point("gate", b, foot="yes", access="no"),
        point("gate", c, access="destination"),
    ]
    cfg, out = project(mine=[road("one", LINE, ENDS), road("two", LINE, ENDS)], gates=gates)
    first = build(cfg, out)
    expected = sorted((p["access"], p["tagged_access"], p["private"]) for p in table(out, "points"))
    # The same candidates in reverse order, split across two files in one source.
    with duckdb.connect() as con:
        con.execute("LOAD spatial")
        for i in range(2):
            con.execute(
                f"""COPY (SELECT * EXCLUDE (file_row_number)
                    FROM read_parquet(?, file_row_number=true)
                    ORDER BY file_row_number DESC LIMIT 3 OFFSET {i * 3})
                    TO '{tmp_path / f"part{i}.parquet"}'""",
                [str(tmp_path / "gates.parquet")],
            )
    cfg.write_text(cfg.read_text().replace("gates.parquet", "part*.parquet"))
    monkeypatch.setattr(loader, "PART", 1)
    monkeypatch.setattr(loader, "cores", lambda: 2)
    second = build(cfg, out)
    for report in (first, second):
        assert report["locations with tied infrastructure points"] == 3
        assert report["tied locations with conflicting access tags"] == 1
        assert report["tied locations with identical tags and name"] == 1
    assert (
        sorted((p["access"], p["tagged_access"], p["private"]) for p in table(out, "points"))
        == expected
    )


def test_resolver_is_isolated_from_setup_tables(project):
    sign = {
        "labels": [{"value": "Downtown", "type": "street"}],
        "from_connector_id": "a",
        "to_segment_id": "exit",
        "to_connector_id": "b",
        "final_heading": "forward",
    }
    out = result(
        project,
        road("in", LINE, ENDS, destinations=[sign]),
        road("exit", LINE, [("b", 0.0), ("c", 1.0)]),
        options="""setup = [
          "CREATE TEMP TABLE labels (way_id BIGINT, field VARCHAR, label VARCHAR, ordinal BIGINT)",
          "CREATE TABLE signs (name VARCHAR)",
          "CREATE TABLE restrictions (id VARCHAR)",
          "CREATE TABLE skipped (code INTEGER)"
        ]""",
    )
    assert [r["forward"] for r in table(out, "signs")] == ["Downtown"]
