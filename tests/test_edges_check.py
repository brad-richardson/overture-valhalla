"""checks/edges.py: comparing two builds edge by edge, on edges written by hand."""

import importlib.util
import itertools
from pathlib import Path

import duckdb
import numpy as np
import pytest

SCRIPT = Path(__file__).parent.parent / "checks" / "edges.py"
spec = importlib.util.spec_from_file_location("edges", SCRIPT)
edges = importlib.util.module_from_spec(spec)
spec.loader.exec_module(edges)

CAR = 1


def test_reach_follows_arcs_one_way():
    src, dst = np.array([0, 1, 3]), np.array([1, 2, 1])
    assert edges.reach(4, src, dst, 0).tolist() == [True, True, True, False]
    assert edges.reach(4, dst, src, 1).tolist() == [True, True, False, True]


def test_labels_join_nodes_through_pairs():
    label = edges.labels(6, np.array([0, 4, 2]), np.array([1, 5, 1]))
    assert label[0] == label[1] == label[2]
    assert label[4] == label[5]
    assert len({label[0], label[3], label[4]}) == 3


def network(con, rows):
    """Edges as (lon0, lat0, lon1, lat1, forward access, reverse access, class, use), joined where
    they touch."""
    con.execute(
        """CREATE TABLE ours (n INT, lon0 DOUBLE, lat0 DOUBLE, lon1 DOUBLE, lat1 DOUBLE, fwd INT,
                              rev INT, class INT, length DOUBLE, use INT,
                              node0 BIGINT AS (hash(lon0, lat0) >> 1),
                              node1 BIGINT AS (hash(lon1, lat1) >> 1))"""
    )
    for n, (x0, y0, x1, y1, fwd, rev, cls, use) in enumerate(rows):
        con.execute("INSERT INTO ours (n, lon0, lat0, lon1, lat1, fwd, rev, class, length, use) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [n, x0, y0, x1, y1, fwd, rev, cls, 1000.0 if cls == 0 else 100.0, use])  # fmt: skip


def test_cut_off_parts_are_found_and_ferries_join_them_only_if_counted():
    con = duckdb.connect()
    network(con, [
        (0, 0, 1, 0, CAR, CAR, 0, 0),  # 0-2: a motorway triangle, the main network
        (1, 0, 1, 1, CAR, CAR, 0, 0),
        (1, 1, 0, 0, CAR, CAR, 0, 0),
        (1, 1, 2, 1, CAR, 0, 5, 0),  # 3-4: one way in and no way back out
        (2, 1, 2, 2, CAR, CAR, 5, 0),
        (0, 0, 0, -1, CAR, CAR, 1, 41),  # 5: a car ferry to an island
        (0, -1, 1, -1, CAR, CAR, 5, 0),  # 6-7: the island's roads
        (1, -1, 1, -2, CAR, CAR, 5, 0),
        (5, 5, 6, 5, 0, 0, 5, 0),  # 8: closed to cars, so not in the network at all
    ])  # fmt: skip

    def parts(ferries):
        edges.drivable(con, "ours", ferries)
        rows = con.execute("SELECT n, main, part FROM ours_main ORDER BY n").fetchall()
        return {n: (main, part) for n, main, part in rows}

    found = parts(ferries=True)
    assert [n for n, (main, _) in found.items() if main] == [0, 1, 2, 5, 6, 7]
    assert found[3][1] == found[4][1] != -1
    assert 8 not in found

    found = parts(ferries=False)
    assert [n for n, (main, _) in found.items() if main] == [0, 1, 2]
    assert found[6][1] == found[7][1] not in (-1, found[3][1])
    assert 5 not in found


A, B, C = (0.0, 0.0), (0.001, 0.0), (0.002, 0.0)
D, E = (0.001, 0.001), (0.001, -0.001)
ENDS = ("s0", "s1", "e0", "e1")
VEHICLES = 1 | 4 | 8 | 64 | 1024  # car, bike, truck, bus, motorcycle


def edge(*points, fwd=CAR, rev=CAR, length=100, node0=None, node1=None, **kw):
    """An edge through these (lon, lat) points. Edges join where their ends are the same."""

    def node(lon, lat):
        return round(lon * 1000) * 1000 + round(lat * 1000) + 500_500

    shape = {f"{end}_{xy}": f"{v:.6f}" for end, q in zip(ENDS, (*points[:2], *points[-2:]))
             for xy, v in zip(("lon", "lat"), q)}  # fmt: skip
    (lon0, lat0), (lon1, lat1) = points[0], points[-1]
    return {**shape, "lon0": lon0, "lat0": lat0, "lon1": lon1, "lat1": lat1, "class": 5,
            "node0": node0 or node(lon0, lat0), "node1": node1 or node(lon1, lat1),
            "fwd": fwd, "rev": rev, "length": length, **kw}  # fmt: skip


def ban(p, j, q, kind="simple", **kw):
    """No going from p through j to q."""
    stretch = {f"{k}_{xy}": f"{v:.6f}" for k, at in zip("pjkq", (p, j, j, q))
               for xy, v in zip(("lon", "lat"), at)}  # fmt: skip
    return {"kind": kind, **stretch, **kw}


def directed(*points, **kw):
    e = edge(*points)
    return {k: v for k, v in e.items() if k[:2] in ENDS} | {"class": 5, "access": CAR, **kw}


@pytest.fixture
def load(tmp_path):
    """A database with both builds, matched, from the rows of each kind of dump."""
    folders = (tmp_path / str(i) for i in itertools.count())

    def make(osm, ours):
        con, folder = duckdb.connect(), next(folders)
        for name, dumps in (("osm", osm), ("ours", ours)):
            (folder / name).mkdir(parents=True)
            for kind, types in edges.TYPES.items():
                text = set(types["VARCHAR"].split())
                columns = " ".join(types.values()).split()
                lines = [columns, *([str(row.get(c, "" if c in text else 0)) for c in columns]
                                    for row in dumps.get(kind, []))]  # fmt: skip
                (folder / name / f"{kind}.0.tsv").write_text(
                    "".join("\t".join(line) + "\n" for line in lines)
                )
            edges.load(con, name, folder / name)
        edges.match(con)
        return con

    return make


def access(con):
    """(forward, backward) in OSM's build, then in ours, for each pair."""
    return con.execute(
        "SELECT o_fwd, o_rev, m_fwd, m_rev FROM matched ORDER BY lon0, lat0"
    ).fetchall()


def test_an_edge_drawn_the_other_way_is_turned_round(load):
    # One-way from A to B in both, and the other way from B to C. Ours are drawn backwards.
    con = load({"edges": [edge(A, B, rev=0), edge(B, C, rev=0)]},
               {"edges": [edge(B, A, fwd=0), edge(C, B, rev=0)]})  # fmt: skip
    assert access(con) == [(1, 0, 1, 0), (1, 0, 0, 1)]
    found = edges.compare(con)["attributes"]
    assert found["car forward"]["% of length"] == found["car backward"]["% of length"] == 50


def test_only_edges_of_about_the_same_length_are_paired(load):
    con = load({"edges": [edge(A, B, length=100), edge(B, C, length=1000), edge(C, D, length=50)]},
               {"edges": [edge(A, B, length=119), edge(B, C, length=1200), edge(C, D, length=90)]})  # fmt: skip
    assert con.execute("SELECT len FROM matched").fetchall() == [(100,)]


def test_roads_across_the_same_box_are_not_paired(load):
    # One runs from the north-west to the south-east, the other from the south-west to the north-east.
    assert access(load({"edges": [edge((0, 0.001), B)]}, {"edges": [edge(A, D)]})) == []


def test_loops_are_paired_by_their_shape(load):
    north, south = (0.001, 0.001), (0.001, -0.001)
    halves = [edge(A, north, C, rev=0), edge(C, south, A, rev=0)]
    con = load({"edges": halves}, {"edges": halves[::-1]})
    assert access(con) == [(1, 0, 1, 0)] * 2
    # A loop with one end, drawn either way round.
    loop = [A, north, C, A]
    con = load({"edges": [edge(*loop, rev=0)]}, {"edges": [edge(*loop[::-1], fwd=0)]})
    assert access(con) in ([(1, 0, 1, 0)], [(0, 1, 0, 1)])


def test_builds_without_restrictions_signs_or_special_nodes(load, tmp_path):
    con = load({"edges": [edge(A, B, length=1000)]}, {"edges": [edge(A, B, length=1000)]})
    found = edges.compare(con)
    found["turns"] = edges.turns(con, tmp_path)
    found["signs"] = edges.signs(con, tmp_path)
    found["points"] = edges.points(con)
    found["connectivity"] = edges.connectivity(con, tmp_path)
    assert found["turns"]["by mode"]["car"] == {"osm": 0, "ours": 0, "both": 0}
    assert "| car | 0 | 0 | 0 |" in edges.markdown(found)


def test_turns_are_the_same_only_on_the_same_stretches(load, tmp_path):
    roads = [edge(A, B), edge(B, C), edge(B, D, rev=0), edge(E, B, rev=0)]
    con = load({"edges": roads, "restrictions": [ban(A, B, C), ban(A, B, D)]},
               {"edges": roads, "restrictions": [ban(A, B, C), ban(D, B, A), ban(A, B, E)]})  # fmt: skip
    found = edges.turns(con, tmp_path)
    assert found["by mode"]["car"] == {"osm": 2, "ours": 3, "both": 1}
    counts = {"open in the other": 1, "closed to cars in the other": 0, "a road differs": 0}
    assert found["only osm (car)"] == {"at a junction": counts}
    # Nobody may drive from D to B, or from B to E, so bans on turning there change nothing.
    assert found["only ours (car)"] == {
        "at a junction": {**counts, "open in the other": 0, "closed to cars in the other": 2}
    }


def test_a_simple_ban_is_for_all_vehicles_at_all_times(load, tmp_path):
    bans = [ban(A, B, C), ban(A, B, D, "complex", modes=4, vias=1)]
    con = load({"edges": [edge(A, B)], "restrictions": bans}, {"edges": [edge(A, B)]})
    assert con.execute("SELECT modes, always FROM osm_turns ORDER BY via_way").fetchall() == [
        (VEHICLES, VEHICLES), (4, 4)]  # fmt: skip
    found = edges.turns(con, tmp_path)["by mode"]
    assert {mode: v["osm"] for mode, v in found.items()} == {
        "car": 1, "bike": 2, "truck": 1, "bus": 1, "motorcycle": 1}  # fmt: skip


def test_a_timed_ban_is_not_one_for_all_times(load, tmp_path):
    roads = [edge(A, B), edge(B, C), edge(B, D)]
    timed = [ban(A, B, q, "complex", modes=CAR, timed=1) for q in (C, D)]
    con = load({"edges": roads, "restrictions": timed},
               {"edges": roads, "restrictions": [ban(A, B, C)]})  # fmt: skip
    found = edges.turns(con, tmp_path)
    assert found["both (car), at different times"] == 1
    assert list(found["only osm (car)"]) == ["at certain times"]


def test_signs_count_as_the_same_only_with_the_same_text(load, tmp_path):
    roads = [edge(A, B), edge(B, C), edge(B, D)]

    def signs(*texts):
        ends = ((A, B), (B, C), (B, D))
        return [directed(*e, signs=t) for e, t in zip(ends, texts)]

    con = load({"edges": roads, "directed": signs("0:0:11", "2:0:Boston|2:0:Quincy", "0:0:4")},
               {"edges": roads, "directed": signs("0:0:12", "2:0:boston")})  # fmt: skip
    found = edges.signs(con, tmp_path)["by type"]
    assert found["exit number"] == {
        "osm": 2, "ours": 1, "both": 1, "same text": 0, "some text the same": 0}  # fmt: skip
    assert found["exit toward"] == {
        "osm": 1, "ours": 1, "both": 1, "same text": 0, "some text the same": 1}  # fmt: skip
    con = load({"edges": roads, "directed": signs("0:0:11A")},
               {"edges": roads, "directed": signs("0:0:11a")})  # fmt: skip
    assert edges.signs(con, tmp_path)["by type"]["exit number"]["same text"] == 1


def spot(x, y):
    return x / 1000, y / 1000


RING = [spot(1, 0), spot(1, 1), spot(1, 2), spot(0, 2), spot(0, 1), spot(0, 0), spot(1, 0)]
MAIN = [edge(a, b, **{"class": 0}) for a, b in itertools.pairwise(RING)]
HOMES = [
    edge(spot(3, 0), spot(3, 1)),
    edge(spot(3, 1), spot(3, 2)),
]  # reached from the main network


def cut_off(load, out, osm, ours):
    """What the report says of the roads only our build cuts off."""
    con = load({"edges": [*MAIN, *HOMES, *osm]}, {"edges": [*MAIN, *HOMES, *ours]})
    found = edges.connectivity(con, out)
    why = {k: v["parts"] for k, v in found["ours: what is on OSM's way there"].items()}
    parts = {k: v["parts"] for k, v in found["ours"]["parts cut off"].items()}
    return parts, why, found["ours: cut off only by construction"]


BY_ROAD, BY_FERRY = "joined by road in osm", "joined by a car ferry in osm"
WAY = spot(1, 0), spot(2, 0), spot(3, 0)  # the way from the main network to the homes


def both(**kw):
    return [edge(*WAY[:2], **kw), edge(*WAY[1:], **kw)]


@pytest.mark.parametrize("ours, why, construction", [
    (both(use=43, fwd=0, rev=0), "construction, closed", 1),
    (both(fwd=0, rev=0), "closed to cars", 0),
    ([], "no edge with the same ends", 0),
    ([edge(WAY[0], WAY[2])], None, 0),  # cut elsewhere, but joined
    (both(rev=0), "one-way the other way", 0),
    (both(fwd=0), "one-way the other way", 0),
    # The last road ends where the homes begin, at a node of its own.
    ([both()[0], edge(*WAY[1:], node1=7)], "the roads touch but are not joined", 0),
])  # fmt: skip
def test_why_a_part_is_cut_off(load, tmp_path, ours, why, construction):
    parts, whys, opened = cut_off(load, tmp_path, both(), ours)
    assert (parts, whys) == (({BY_ROAD: 1}, {why: 1}) if why else ({}, {}))
    assert opened["parts"] == construction


def test_a_road_that_leads_nowhere_is_not_why_a_part_is_cut_off(load, tmp_path):
    # The homes have a dead end under construction. What cuts them off is the road that is missing.
    spur = spot(3, 2), spot(3, 3)
    parts, whys, opened = cut_off(
        load, tmp_path, [*both(), edge(*spur)], [edge(*spur, use=43, fwd=0, rev=0)]
    )
    assert parts == {BY_ROAD: 1}
    assert (whys, opened["parts"]) == ({"no edge with the same ends": 1}, 0)


def test_a_part_osm_joins_only_by_ferry_is_counted_apart(load, tmp_path):
    assert cut_off(load, tmp_path, both(use=41), both(use=41, fwd=0, rev=0))[:2] == (
        {BY_FERRY: 1}, {})  # fmt: skip
    # In our build, a ferry that takes cars joins them.
    assert cut_off(load, tmp_path, both(use=41), both(use=41))[0] == {}
    # The way it joins them by road is what counts, even if the ferry is shorter.
    ferry = WAY[0], WAY[2]
    osm = [*both(length=1000), edge(*ferry, use=41)]
    parts, why, _ = cut_off(load, tmp_path, osm, [edge(*ferry, use=41, fwd=0, rev=0)])
    assert (parts, why) == ({BY_ROAD: 1}, {"no edge with the same ends": 1})


def test_one_way_roads_are_followed_the_way_they_run(load, tmp_path):
    # One road leads to the homes and another away. Ours has both, but the second is in two pieces that
    # don't meet, so nothing on the way is closed or runs the wrong way.
    there, middle = edge(WAY[0], WAY[2], rev=0), spot(2, 1)
    back = [edge(WAY[2], middle, rev=0), edge(middle, WAY[0], rev=0)]
    broken = [back[0], {**back[1], "node0": 7}]
    parts, why, _ = cut_off(load, tmp_path, [there, *back], [there, *broken])
    assert (parts, why) == ({BY_ROAD: 2}, {"the same": 2})


def test_mismatched_tiles_leave_both_dumps_alone(tmp_path, monkeypatch, capsys):
    graph = tmp_path / "graph"
    graph.mkdir()
    (graph / "manifest.json").write_text('{"versions":{"valhalla":"mismatch"}}')
    monkeypatch.setattr("sys.argv", ["edges.py", "osm", str(tmp_path)])
    monkeypatch.setattr(edges, "build_image", lambda: pytest.fail("unexpected Docker call"))
    with pytest.raises(SystemExit):
        edges.main()
    assert "matching VALHALLA_VERSION" in capsys.readouterr().err
