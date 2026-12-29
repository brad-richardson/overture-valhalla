"""Known-answer trips through part of a road, without a running service."""

from contextlib import nullcontext
from pathlib import Path

import duckdb
import pytest

from overture_valhalla.lookup import NoRoute, ValhallaError


@pytest.fixture
def expected(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).parent.parent / "checks"))
    import expected

    monkeypatch.setattr(expected, "WORK", tmp_path)
    monkeypatch.setattr(expected, "build_image", lambda: None)
    monkeypatch.setattr(expected, "built", lambda *args: tmp_path / "out")
    monkeypatch.setattr("sys.argv", ["expected.py", "example"])
    # The middle half runs from (0, 0) to (0.001, 0), about 111 m.
    with duckdb.connect() as con:
        con.execute("INSTALL spatial; LOAD spatial")
        con.execute(
            """COPY (SELECT 'a' AS id,
                      ST_GeomFromText('LINESTRING(-0.0005 0, 0.0015 0)') AS geometry,
                      [{'connector_id': 'corner', 'at': 1.0}] AS connectors
                   UNION ALL SELECT 'b', ST_GeomFromText('LINESTRING(0.0015 0.001, 0.0015 0)'),
                      [{'connector_id': 'corner', 'at': 1.0}]
                   UNION ALL SELECT 'bridge', ST_GeomFromText('LINESTRING(0.0015 0.001, 0.0015 0)'),
                      [{'connector_id': 'elsewhere', 'at': 1.0}])
               TO ? (FORMAT parquet)""",
            [str(tmp_path / "segments.parquet")],
        )
    return expected


def reply(shape, km):
    def call(action, body):
        assert action == "route"
        return {"trip": {"summary": {"length": km}, "legs": [{"shape": shape}]}}

    return call


@pytest.mark.parametrize(
    ("shape", "km", "outcome"),
    [
        ("???o}@", 0.111, "use"),  # straight through
        ("??o}@??o}@n}@?", 0.334, "avoid"),  # three sides of the block
        ("??o}@?n}@??o}@", 0.334, "unclear"),  # a loop, then the whole interval
        ("??gEg^fEg^", 0.113, "unclear"),  # short, but 11 m away in the middle
        ("o}@?n}@o}@", 0.157, "off_target"),  # starts 111 m away
        ("??o}@o}@", 0.157, "off_target"),  # ends 111 m away
        ("", 0.0, "unclear"),
    ],
)
def test_shape_and_length_must_agree(expected, shape, km, outcome):
    case = expected.Case("test", "here", "auto", "a", (0.25, 0.75), "use", (), "")
    where = expected.places(expected.WORK / "segments.parquet", [case])
    assert expected.run(reply(shape, km), case, where[case])[0] == outcome


def test_no_route_never_counts_as_avoidance_and_stale_cases_are_reported(expected, monkeypatch):
    case = expected.Case("drive", "here", "auto", "a", (0.25, 0.75), "avoid", (), "issue", "use")
    stale = case._replace(name="missing", segment="old-id")
    monkeypatch.setattr(expected, "cases", lambda: [stale, case])

    def no_route(*args):
        raise NoRoute()

    monkeypatch.setattr(expected, "serve", lambda path, **kw: nullcontext(no_route))
    assert expected.main() == 1
    text = (expected.WORK / "expected.md").read_text()
    assert "**FAIL** (stale)" in text and "old-id" in text
    assert "**FAIL** (no_route)" in text


def test_only_the_documented_outcome_can_be_waived(expected, monkeypatch):
    case = expected.Case("drive", "here", "auto", "a", (0.75, 0.25), "avoid", (), "issue")
    monkeypatch.setattr(expected, "cases", lambda: [case])
    # Reverse trip along the segment. The issue reference alone cannot waive it.
    monkeypatch.setattr(expected, "serve", lambda path, **kw: nullcontext(reply("?o}@?n}@", 0.111)))
    assert expected.main() == 1
    case = case._replace(known_failure="use")
    assert expected.main() == 0
    assert "known failure (use)" in (expected.WORK / "expected.md").read_text()
    case = case._replace(expect="use", known_failure="avoid")
    assert expected.main() == 0
    assert "unexpected pass" in (expected.WORK / "expected.md").read_text()


def test_engine_errors_are_not_routing_decisions(expected, monkeypatch):
    case = expected.cases()[0]._replace(segment="a")
    where = expected.places(expected.WORK / "segments.parquet", [case])

    def broken(*args):
        raise ValhallaError("unavailable")

    with pytest.raises(ValhallaError, match="unavailable"):
        expected.run(broken, case, where[case])


def test_a_missing_route_cannot_be_waived_in_toml(expected, monkeypatch):
    monkeypatch.setattr(expected, "HERE", expected.WORK)
    (expected.WORK / "expected.toml").write_text(
        '[[case]]\nname = "test"\nexpect = "avoid"\nissue = "issue"\nknown_failure = "no_route"\n'
    )
    with pytest.raises(SystemExit, match="known_failure"):
        expected.cases()


def test_turn_in_travel_order_needs_shared_connector(expected):
    case = expected.Case(
        "turn",
        "here",
        "auto",
        "a",
        (0.5, 1.0),
        "avoid",
        (),
        "",
        turn=expected.Section("b", (1.0, 0.0)),
    )
    bridge = case._replace(turn=expected.Section("bridge", (1.0, 0.0)))
    backwards = case._replace(turn=expected.Section("b", (0.0, 1.0)))
    missing = case._replace(turn=expected.Section("gone", (1.0, 0.0)))
    where = expected.places(expected.WORK / "segments.parquet", [case, bridge, backwards, missing])
    assert list(where) == [case]
    point = where[case]
    assert point.start == (0.0005, 0)
    assert point.end == (0.0015, 0.001)
    assert 220 < point.meters < 223
    assert expected.run(reply("?g^?o}@o}@?", 0.222), case, point)[0] == "use"
    assert expected.run(reply("?g^?n}@o}@??_|B", 0.445), case, point)[0] == "avoid"


def test_local_departure_on_both_builds_and_selector(expected, monkeypatch):
    case = expected.Case(
        "morning",
        "here",
        "truck",
        "a",
        (0.25, 0.75),
        "use",
        (("weight", 12.0),),
        "",
        depart="2026-12-14T07:00",
    )
    monkeypatch.setattr(expected, "cases", lambda: [case, case._replace(name="other")])
    monkeypatch.setattr(expected, "OSM", expected.WORK)
    (expected.OSM / "here.osm.pbf").touch()
    monkeypatch.setattr("sys.argv", ["expected.py", "example", "--osm", "--case", "morning"])
    requests = []

    def start(path, *, timezones):
        assert timezones

        def call(action, body):
            requests.append(body)
            return reply("???o}@", 0.111)(action, body)

        return nullcontext(call)

    monkeypatch.setattr(expected, "serve", start)
    monkeypatch.setattr(expected, "serve_osm", start)
    assert expected.main() == 0
    assert len(requests) == 2
    for body in requests:
        assert body["date_time"] == {"type": 1, "value": case.depart}
        assert body["costing_options"] == {"truck": {"weight": 12.0}}
    text = (expected.WORK / "expected.md").read_text()
    assert case.depart in text and "other" not in text


@pytest.mark.parametrize(
    "value", ['"2026-02-31T12:00"', '"2026-12-14T12:00Z"', "2026-12-14T12:00:00"]
)
def test_depart_needs_a_local_time_string(expected, monkeypatch, value):
    monkeypatch.setattr(expected, "HERE", expected.WORK)
    (expected.WORK / "expected.toml").write_text(
        f'[[case]]\nname = "test"\nexpect = "avoid"\ndepart = {value}\n'
    )
    with pytest.raises(SystemExit, match="depart"):
        expected.cases()


def test_unknown_city_stops_before_building(expected, monkeypatch):
    monkeypatch.setattr("sys.argv", ["expected.py", "--city", "unknown"])
    with pytest.raises(SystemExit) as exc:
        expected.main()
    assert exc.value.code == 2


def test_duplicate_case_name(expected, monkeypatch, tmp_path):
    monkeypatch.setattr(expected, "HERE", tmp_path)
    entry = """
[[case]]
name = "West"
city = "boston"
mode = "auto"
segment = "x"
along = [0,1]
expect = "use"
"""
    (tmp_path / "expected.toml").write_text(entry * 2)
    with pytest.raises(SystemExit, match="duplicate case name"):
        expected.cases()


def test_case_evidence_links_ordered_rules_and_native_coverage(expected, project, tmp_path):
    import json

    from conftest import deny, road
    from test_build import ENDS, LINE, rule

    from overture_valhalla.loader import build

    case = expected.Case("delivery", "here", "truck", "a", (0.9, 0.1), "avoid", (), "")
    missing = case._replace(segment="missing")
    rules = [deny(heading="backward"), rule("allowed", mode=["hgv"], using=["at_destination"])]
    config, out = project(segments=[road("a", LINE, ENDS, access_restrictions=rules)])
    build(config, out)
    data = json.loads((out / "manifest.json").read_text())
    data["tiles"] = {"coverage": {"node_records": 2}, "timezone_sha256": "abc"}
    (tmp_path / "graph").mkdir()
    target = tmp_path / "graph/manifest.json"
    target.write_text(json.dumps(data))
    observed = expected.evidence(out, tmp_path, [case, missing])
    assert observed["timezone_sha256"] == "abc"
    assert observed["coverage"] == {"node_records": 2}
    assert observed["segments"]["missing"] is None
    assert observed["segments"]["a"]["access_restrictions"] == rules
    assert "directional_ban_preserved" in observed["segments"]["a"]["inferences"]
    target.write_text(json.dumps({**data, "build_id": -1}))
    with pytest.raises(ValueError, match="match the build"):
        expected.evidence(out, tmp_path, [case])
