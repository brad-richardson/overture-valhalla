"""checks/edges.py: which roads cars can't reach from the main network."""

import importlib.util
from pathlib import Path

import duckdb
import numpy as np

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
    """Edges as (lon0, lat0, lon1, lat1, forward access, reverse access, class, use)."""
    con.execute(
        """CREATE TABLE ours (n INT, lon0 DOUBLE, lat0 DOUBLE, lon1 DOUBLE, lat1 DOUBLE, fwd INT,
                              rev INT, class INT, length DOUBLE, use INT)"""
    )
    for n, (x0, y0, x1, y1, fwd, rev, cls, use) in enumerate(rows):
        con.execute("INSERT INTO ours VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
