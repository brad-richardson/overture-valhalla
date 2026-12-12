import pytest
from conftest import parquet, road, tsv, when

from overture_valhalla.loader import SchemaError, build

LINE = [(0, 0), (0.001, 0), (0.002, 0)]
ENDS = [("a", 0.0), ("b", 1.0)]


def result(project, *rows, **kw):
    cfg, out = project(mine=list(rows), **kw)
    build(cfg, out)
    return out


def ways(out):
    """Ways joined with the segment each came from, in order."""
    return [{**w, **m} for w, m in zip(tsv(out / "ways.tsv"), parquet(out / "way_map.parquet"))]


def ends(out):
    """way id -> (first node, last node)"""
    found = {}
    for n in tsv(out / "waynodes.tsv"):
        found.setdefault(int(n["way_index"]) + 1, []).append(n["node_id"])
    return {w: (ids[0], ids[-1]) for w, ids in found.items()}


def skipped(out):
    return {(r["segment_id"], r["reason"]) for r in parquet(out / "skipped.parquet")}


def test_only_required_columns_and_any_string_id(project):
    out = result(project, road("my road/ä 1", LINE, ENDS))
    (way,) = ways(out)
    assert (way["segment_id"], way["source"]) == ("my road/ä 1", "mine")
    assert (way["auto_f"], way["auto_b"], way["name"]) == ("1", "1", "")
    assert skipped(out) == set()


def test_cut_at_connectors_and_shared_between_sources(project):
    cfg, out = project(
        base=[road("base", LINE, [*ENDS, ("mid", 0.5)])],
        mine=[road("side", [(0.001, 0), (0.001, 0.001)], [("mid", 0.0), ("end", 1.0)])],
    )
    build(cfg, out)
    assert [(w["segment_id"], w["from_frac"], w["to_frac"]) for w in ways(out)] == [
        ("base", 0.0, 0.5), ("base", 0.5, 1.0), ("side", 0.0, 1.0)]  # fmt: skip
    e = ends(out)
    assert e[1][1] == e[2][0] == e[3][0]
    assert len({n for pair in e.values() for n in pair}) == 4


def test_crossing_without_a_shared_connector_does_not_join(project):
    out = result(
        project,
        road("ground", LINE, ENDS),
        road("bridge", [(0.001, -0.001), (0.001, 0), (0.001, 0.001)], [("c", 0.0), ("d", 1.0)]),
    )
    nodes = tsv(out / "waynodes.tsv")
    middle = {n["node_id"] for n in nodes if (n["lon"], n["lat"]) == ("0.0010000", "0.0000000")}
    assert len(middle) == 2


def test_later_source_replaces_same_id(project):
    cfg, out = project(
        base=[road("x", LINE, ENDS, names={"primary": "Old"})],
        mine=[road("x", LINE, [*ENDS, ("gate", 0.25)], names={"primary": "New"})],
    )
    assert build(cfg, out)["replaced"] == 1
    assert [(w["name"], w["source"]) for w in ways(out)] == [("New", "mine")] * 2
    cut = [n for n in tsv(out / "waynodes.tsv") if n["intersection"] == "1"][1]
    assert float(cut["lon"]) == pytest.approx(0.0005)


def test_connectors_close_together_stay_separate(project):
    # 0.0001 of 222 m is 2 cm, well inside the distance at which a cut reuses a vertex.
    out = result(project, road("x", LINE, [*ENDS, ("m", 0.5), ("n", 0.5001)]),
                 road("y", [(0.001, 0), (0.001, 0.001)], [("n", 0.0), ("z", 1.0)]))  # fmt: skip
    e = ends(out)
    assert e[3][0] == e[4][0] and e[4][0] != e[2][0]
    assert skipped(out) == set()


def test_two_connectors_on_one_spot_is_reported(project):
    out = result(project, road("x", LINE, [*ENDS, ("m", 0.5), ("n", 0.5)]))
    assert skipped(out) == {("x", "connector: another connector is at the same position")}


def test_last_matching_access_rule_wins(project):
    def rule(kind, between=None, **kw):
        return {"access_type": kind, "when": when(**kw) if kw else None, "between": between}

    out = result(
        project,
        road("oneway", LINE, ENDS, access_restrictions=[rule("denied", heading="backward")]),
        road("reopened", LINE, ENDS, access_restrictions=[rule("denied"), rule("allowed", mode=["car"])]),
        road("bikes", LINE, ENDS, access_restrictions=[rule("denied", mode=["bicycle"])]),
        road("private", LINE, ENDS, access_restrictions=[rule("allowed", recognized=["as_private"])]),
        road("part", LINE, ENDS, access_restrictions=[rule("denied", between=[0.0, 0.5])]),
        road("timed", LINE, ENDS, access_restrictions=[rule("denied", during="Mo-Fr 07:00-09:00")]),
    )  # fmt: skip
    got = {}
    for w in ways(out):
        access = (w["auto_f"], w["auto_b"], w["dest_only"])
        got.setdefault(w["segment_id"], []).append(access)
    assert got == {
        "oneway": [("1", "0", "0")],
        "reopened": [("1", "1", "0")],
        "bikes": [("1", "1", "0")],
        "private": [("1", "1", "1")],
        "part": [("0", "0", "0"), ("1", "1", "0")],
        "timed": [("1", "1", "0")],
    }
    assert skipped(out) == {("timed", "access rule: time of day")}


def test_speed_limits(project):
    def limit(value, unit, **kw):
        return {"max_speed": {"value": value, "unit": unit}, "between": None,
                "when": when(**kw) if kw else None}  # fmt: skip

    out = result(
        project,
        road("mph", LINE, ENDS, speed_limits=[limit(30, "mph")]),
        road("split", LINE, ENDS, speed_limits=[limit(50, "km/h", heading="forward")]),
        road("none", LINE, ENDS),
    )
    got = {w["segment_id"]: w for w in ways(out)}
    assert (got["mph"]["speed_f"], got["mph"]["speed_limit"]) == ("48.3", "48.3")
    assert (got["split"]["tagged_f"], got["split"]["tagged_b"]) == ("1", "0")
    assert (got["none"]["speed"], got["none"]["tagged_f"]) == ("35", "0")


def test_closed_part_is_left_out(project):
    flags = [{"values": ["is_under_construction"], "between": [0.5, 1.0]}]
    out = result(project, road("x", LINE, ENDS, road_flags=flags))
    assert [(w["from_frac"], w["to_frac"]) for w in ways(out)] == [(0.0, 0.5)]
    assert skipped(out) == {("x", "road closed: under construction or abandoned")}


def test_turn_restrictions(project):
    def no(sequence, heading="forward", final="forward"):
        steps = [{"connector_id": c, "segment_id": s} for c, s in sequence]
        return {"sequence": steps, "final_heading": final, "between": None,
                "when": when(heading=heading)}  # fmt: skip

    out = result(
        project,
        road("in", LINE, ENDS, prohibited_transitions=[
            no([("b", "out")]), no([("b", "out"), ("c", "far")]), no([("b", "gone")])]),
        road("out", [(0.002, 0), (0.002, 0.001)], [("b", 0.0), ("c", 1.0)]),
    )  # fmt: skip
    (r,) = tsv(out / "restrictions.tsv")
    by_segment = {w["segment_id"]: w["way_id"] for w in ways(out)}
    assert (int(r["from_way"]), int(r["to_way"])) == (by_segment["in"], by_segment["out"])
    assert r["via_node"] == ends(out)[by_segment["in"]][1]
    assert {reason for _, reason in skipped(out)} == {
        "turn restriction: more than one connector", "turn restriction: segment not in the data"
    }  # fmt: skip


def test_names_cannot_break_the_files(project):
    out = result(project, road("x", LINE, ENDS, names={"primary": 'A\t"B\nC'}))
    assert ways(out)[0]["name"] == 'A "B C'


def test_non_roads_are_left_out(project):
    out = result(project, road("rail", LINE, [], subtype="rail"), road("walk", LINE, ENDS, cls="footway"),
                 road("x", LINE, ENDS))  # fmt: skip
    assert [w["segment_id"] for w in ways(out)] == ["x"]
    assert skipped(out) == {("walk", "not a car road")}


@pytest.mark.parametrize(
    "rows, message",
    [
        ([road("x", LINE, [])], "1 road(s) without connectors"),
        ([road("x", LINE, [("a", 0.0), ("b", 120.0)])], "no `at` between 0 and 1"),
        ([road("x", LINE, [("a", None)])], "no `at` between 0 and 1"),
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
