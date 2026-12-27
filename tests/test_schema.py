"""How we follow Overture's models, and how sources with other columns are read."""

import pytest
from conftest import road, when
from overture.schema.base.infrastructure import InfrastructureClass
from overture.schema.common.scoping import TravelMode
from overture.schema.transportation import RoadClass, RoadFlag, RoadSubclass, RoadSurface
from test_build import ENDS, LINE, modes, result, ways

from overture_valhalla import rules
from overture_valhalla.loader import SchemaError, build
from overture_valhalla.schema import POINT_CLASSES, ROAD_CLASSES, columns, problem

DENIED = [{"access_type": "denied", "when": when(heading="backward"), "between": None}]


@pytest.mark.parametrize(
    "enum, handled",
    [
        (RoadClass, ROAD_CLASSES),
        (RoadSubclass, {"driveway", "alley", "parking_aisle", "sidewalk", "crosswalk",
                        "cycle_crossing", "link"}),
        (RoadSurface, {"paved", "metal", "paving_stones", "dirt", "unpaved", "gravel", "unknown"}),
        (RoadFlag, {"is_bridge", "is_link", "is_tunnel", "is_under_construction", "is_abandoned",
                    "is_indoor", "is_covered"}),
        (TravelMode, rules.MODES),
    ],
)  # fmt: skip
def test_we_handle_every_value_in_the_schema(enum, handled):
    """Fails when Overture adds a value, so that someone decides what it means in Valhalla."""
    assert {x.value for x in enum} == set(handled)


def test_infrastructure_classes_exist():
    assert set(POINT_CLASSES) <= {x.value for x in InfrastructureClass}


def test_types_come_from_the_models():
    assert columns()["connectors"] == 'STRUCT("connector_id" VARCHAR, "at" DOUBLE)[]'
    assert columns()["road_flags"] == 'STRUCT("values" VARCHAR[], "between" DOUBLE[])[]'


def test_bad_values_are_explained_in_the_schema_terms(project):
    bad = [{"access_type": "denied", "when": when(mode=["hovercraft"]), "between": None}]
    cfg, out = project(mine=[road(i, LINE, ENDS, access_restrictions=bad) for i in "abc"])
    with pytest.raises(SchemaError) as err:
        build(cfg, out)
    assert "mine: 3 row(s) with a bad access_restrictions, such as 'a': when.mode: Input should be" in (
        str(err.value)
    )  # fmt: skip
    assert "'bicycle'" in str(err.value)
    assert problem("access_restrictions", [{"access_type": "denied", "between": [0.5, 0.2]}])


def custom(project, columns, select):
    """One road from a table with columns of its own."""
    cfg, out = project(mine=[road("x", LINE, ENDS)])
    cfg.write_text(
        cfg.read_text().replace(
            'path = "mine.parquet"',
            f'query = "SELECT geometry, connectors, {select} FROM '
            f"read_parquet('{cfg.parent / 'mine.parquet'}')\"\ncolumns = {{ {columns} }}",
        )
    )
    build(cfg, out)
    return out


def test_columns_can_have_other_names(project):
    out = custom(
        project,
        """id = "road no", class = "lower(kind)", names = "{'primary': street}" """,
        "7 AS \\\"road no\\\", 'PRIMARY' AS kind, 'Elm St' AS street, 'ignored' AS class",
    )
    (way,) = ways(out)
    assert (way["segment_id"], way["road_class"], way["name"]) == ("7", "2", "Elm St")


def test_a_column_we_do_not_read_is_refused(project):
    with pytest.raises(SchemaError, match="mine: columns: klass is not something we read"):
        custom(project, 'klass = "kind"', "'primary' AS kind")


def test_overlay_changes_only_what_it_has(project):
    rows = [road(i, LINE, ENDS, names={"primary": "Old"}, access_restrictions=DENIED) for i in "ab"]
    cfg, out = project(
        mine=rows,
        fixes=[{"id": "a", "names": {"primary": "New"}, "access_restrictions": None},
               {"id": "b", "names": None, "access_restrictions": []},
               {"id": "gone", "names": {"primary": "Nowhere"}, "access_restrictions": None}],
    )  # fmt: skip
    summary = build(cfg, out)
    a, b = ways(out)
    assert (a["name"], modes(a)[1] & rules.CAR) == ("New", 0)
    assert (b["name"], modes(b)[1] & rules.CAR) == ("Old", rules.CAR)  # an empty list clears
    assert {w["source"] for w in (a, b)} == {"mine"}
    assert (summary["changed by fixes"], summary["ids in fixes without a segment"]) == (2, 1)


def test_overlay_counts_real_changes_once_per_id(project):
    cfg, out = project(
        base=[road(i, LINE, ENDS, names={"primary": "Old"}) for i in "abcd"],
        fixes=[
            {"id": "a", "names": None, "access_restrictions": None},
            {"id": "b", "names": {"primary": "Old"}, "access_restrictions": None},
            {"id": "c", "names": None, "access_restrictions": []},
            {"id": "d", "names": {"primary": "New"}, "access_restrictions": DENIED},
        ],
    )
    summary = build(cfg, out)
    assert summary["matched by fixes"] == 4
    assert summary["changed by fixes"] == 1
    assert summary["unchanged by fixes"] == 3
    assert summary["ids in fixes without a segment"] == 0


def test_overlay_counts_include_previous_edits(project):
    cfg, out = project(
        base=[road(i, LINE, ENDS, access_restrictions=DENIED) for i in "ab"],
        clear=[{"id": i, "access_restrictions": []} for i in "ab"],
        repeat=[{"id": "a", "access_restrictions": []}],
        restore=[{"id": "b", "access_restrictions": DENIED}],
    )
    summary = build(cfg, out)
    assert summary["changed by clear"] == 2
    assert summary["unchanged by repeat"] == 1
    assert summary["changed by restore"] == 1
    a, b = ways(out)
    assert modes(a)[1] & rules.CAR
    assert not modes(b)[1] & rules.CAR


def test_sources_apply_in_order(project):
    first, second = ({"id": "a", "names": {"primary": n}} for n in ("First", "Second"))
    old = road("a", LINE, ENDS, names={"primary": "Old"})
    assert ways(result(project, old, x=[first], y=[second]))[0]["name"] == "Second"
    # A whole segment replaces everything before it, overlays included.
    cfg, out = project(mine=[old], x=[first], y=[old], z=[{"id": "a", "names": {"primary": "Old"}}])
    summary = build(cfg, out)
    assert ways(out)[0]["name"] == "Old"
    assert summary["matched by x"] == summary["changed by x"] == 0
    assert summary["ids in x without a segment"] == 0
    assert summary["ids in x with a later segment"] == 1
    assert summary["unchanged by z"] == 1


@pytest.mark.parametrize(
    "row, message",
    [
        ({"id": "a", "class": "boulevard"}, "1 row(s) with a bad class"),
        ({"id": "a", "subtype": "water"}, "cannot change subtype"),
        ({"id": "a"}, "at least one column"),
    ],
)
def test_bad_overlays(project, row, message):
    cfg, out = project(mine=[road("a", LINE, ENDS)], fixes=[row])
    with pytest.raises(SchemaError) as err:
        build(cfg, out)
    assert "fixes: " in str(err.value) and message in str(err.value)
