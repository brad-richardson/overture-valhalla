"""The path and the retrace can disagree even when given identical geometry."""

import json

import pytest
from conftest import road

from overture_valhalla import attribution, cli, loader, lookup, runtime
from overture_valhalla.attribution import Edge, difference
from overture_valhalla.compare import Trip

A = (0.002, 0.001)
B = (0.018, 0.001)
FIRST = Edge(101, 1, 0.2, 1)
SECOND = Edge(102, 2, 0, 0.8)
RETURN = Edge(103, 1, 0, 0.9)
ROWS = {1: ("a", "roads", 0.25, 0.5), 2: ("b", "roads", 0, 1), 3: ("c", "roads", 0, 1)}


def test_first_extra_edge_at_destination():
    # london-auto-6 ends at a junction. The retrace continues onto another road.
    extra = SECOND._replace(start=0, end=0)
    diff = difference([FIRST, RETURN], [FIRST, extra], ROWS)
    assert diff["kind"] == "endpoint" and diff["index"] == 1
    assert diff["direct"]["way_id"] == 1 and diff["trace"]["way_id"] == 2
    assert diff["trace"]["travel_on_edge"] == [0, 0]


def test_interior_replacement_with_repeated_visits():
    # As in london-bicycle-47, the endpoints agree but one internal segment changes.
    # The cycleway and the service road share both connectors.
    other = Edge(104, 3, 0, 1)
    diff = difference([FIRST, SECOND, RETURN], [FIRST, other, RETURN], ROWS)
    assert diff["kind"] == "interior" and diff["index"] == 1
    assert diff["direct"]["segment_id"] == "b" and diff["trace"]["segment_id"] == "c"
    assert difference([FIRST, SECOND, RETURN], [FIRST, SECOND], ROWS)["kind"] == "endpoint"
    assert difference([FIRST, SECOND], [RETURN, SECOND], ROWS)["kind"] == "same_segments"


def test_travel_fraction_is_on_directed_edge():
    diff = difference([FIRST, SECOND], [SECOND], ROWS)
    assert diff["direct"]["way_on_segment"] == [0.25, 0.5]
    assert diff["direct"]["travel_on_edge"] == [0.2, 1]


def test_retrace_checks_every_chunk_and_joins_partial_edges(monkeypatch):
    monkeypatch.setattr(lookup, "_pieces", lambda _: [[], []])

    def call(action, body):
        return {"osm_changeset": next(ids), "edges": [{"way_id": 1, "id": 101, **next(fractions)}]}

    for last in (8, 9):
        ids = iter([8, last])
        fractions = iter(
            [
                {"source_percent_along": 0.2, "target_percent_along": 0.5},
                {"source_percent_along": 0.5},
            ]
        )
        if last == 8:
            assert attribution.retrace(call, "", "auto", 8) == ([FIRST], 2)
        else:
            with pytest.raises(lookup.ValhallaError, match="does not match"):
                attribution.retrace(call, "", "auto", 8)


def _reply(v, builds):
    legs = [
        v.TripLeg(
            osm_changeset=b,
            shape="??AA",
            node=[
                v.TripLegNode(
                    edge=v.TripLegEdge(
                        id=101, way_id=1, source_along_edge=0.25, target_along_edge=1
                    )
                ),
                v.TripLegNode(),
            ],
        )
        for b in builds
    ]
    return v.Api(trip=v.Trip(routes=[v.TripRoute(legs=legs)])).SerializeToString()


def test_direct_checks_every_leg():
    v = pytest.importorskip("valhalla_proto.valhalla")
    with pytest.raises(lookup.ValhallaError, match="does not match"):
        attribution.direct(lambda *_: _reply(v, [8, 9]), [A, B, A], "auto", 8)
    with pytest.raises(lookup.ValhallaError, match="Protobuf"):
        attribution.direct(lambda *_: b"", [A, B], "auto", 8)


@pytest.mark.parametrize("export", [True, False])
def test_csv_selection_mode_departure_and_counts(project, monkeypatch, tmp_path, capsys, export):
    v = pytest.importorskip("valhalla_proto.valhalla")
    config, out = project(roads=[road("a", [A, B], [("u", 0), ("v", 1)])])
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "build"
    loader.build(config, out, export_map=export)
    build = lookup.map_id(out)

    def call(action, body):
        if isinstance(body, bytes):
            options = v.Api.FromString(body).options
            assert options.costing_type == v.CostingType.bicycle
            assert options.date_time_type == v.OptionsDateTimeType.depart_at
            assert options.date_time == "2026-06-15T08:00"
            return _reply(v, [build])
        if action == "route":
            return {"trip": {"legs": [{"shape": "??AA"}]}}
        assert body["shape"] == [{"lon": 0, "lat": 0}, {"lon": 1e-6, "lat": 1e-6}]
        return {"osm_changeset": build, "edges": [{"way_id": 1, "id": 101}]}

    csv = tmp_path / "trips.csv"
    csv.write_text(
        "id,mode,from_lon,from_lat,to_lon,to_lat,depart\n"
        "a,auto,0,0,1,1,\nb,bicycle,0,0,1,1,2026-06-15T08:00\n"
    )
    monkeypatch.setattr(cli, "http", lambda url: call)
    monkeypatch.setattr("sys.argv", ["x", "check-attribution", str(csv), "--trip", "b"])
    assert cli.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["trips"] == {"b": {"kind": "same_edges", "same_json_shape": True}}
    assert report["requests"] == {"direct": 1, "json": 1, "trace": 1}


@pytest.mark.docker
def test_known_path_partial_edges_and_return_leg(image, project):
    pytest.importorskip("valhalla_proto")
    config, out = project(
        roads=[
            road("west", [(0, 0.001), (0.01, 0.001)], [("u", 0), ("v", 1)]),
            road("east", [(0.01, 0.001), (0.02, 0.001)], [("v", 0), ("w", 1)]),
        ]
    )
    loader.build(config, out)
    way_map = out / "way_map.parquet"
    with runtime.serve(out) as call, lookup.open_map(way_map) as mapping:
        legs = attribution.direct(call, [A, B, A], "auto", mapping.build_id)
        by_way = {
            r[0]: r[1:]
            for r in mapping.read({e.way_id for _, leg in legs for e in leg}, details=True)
        }
        assert [[by_way[e.way_id][0] for e in leg] for _, leg in legs] == [
            ["west", "east"],
            ["east", "west"],
        ]
        for _, leg in legs:
            assert leg[0].start == pytest.approx(0.2, abs=0.01)
            assert leg[-1].end == pytest.approx(0.8, abs=0.01)
        report = attribution.check(call, way_map, [Trip("out", "auto", A, B)])
        assert report["counts"] == {"same_edges": 1}
        assert report["trips"]["out"]["same_json_shape"]


def test_binary_no_route_labeled_as_json(monkeypatch):
    import io
    import urllib.error

    v = pytest.importorskip("valhalla_proto.valhalla")
    error = v.Api(info=v.Info(errors=[v.CodedDescription(code=442, description="No path")]))

    def fail(req, timeout):
        raise urllib.error.HTTPError(
            req.full_url,
            400,
            "Bad Request",
            {"Content-Type": "application/json"},
            io.BytesIO(error.SerializeToString()),
        )

    monkeypatch.setattr("urllib.request.urlopen", fail)
    with pytest.raises(lookup.NoRoute, match="No path"):
        attribution.direct(lookup.http("http://example.org"), [A, B], "auto", 8)


def test_route_availability_is_compared_even_if_one_request_fails(project):
    v = pytest.importorskip("valhalla_proto.valhalla")
    config, out = project(roads=[road("a", [A, B], [("u", 0), ("v", 1)])])
    loader.build(config, out)
    way_map = out / "way_map.parquet"

    def missing():
        raise lookup.NoRoute("No path")

    answers = iter(
        [
            missing,
            missing,
            missing,
            dict,
            lambda: _reply(v, [lookup.map_id(way_map)]),
            missing,
        ]
    )
    report = attribution.check(
        lambda *_: next(answers)(), way_map, [Trip(i, "auto", A, B) for i in "abc"]
    )
    assert report["counts"] == {"no_route": 1, "direct_only": 1, "json_only": 1}
    assert report["requests"] == {"direct": 3, "json": 3}
