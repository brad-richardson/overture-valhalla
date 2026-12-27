"""Compare the route's own directed edges with a retrace of the same shape."""

from collections import Counter
from difflib import SequenceMatcher
from itertools import groupby, zip_longest
from statistics import median
from time import perf_counter
from typing import NamedTuple

from . import lookup
from .lookup import NoRoute, ValhallaError


class Edge(NamedTuple):
    id: int
    way_id: int
    start: float
    end: float


def _bindings():
    try:
        from valhalla_proto import valhalla
    except ImportError as exc:
        raise ValhallaError(
            "Install the direct extra with 'uv run --extra direct overture-valhalla check-attribution ...'"
        ) from exc
    return valhalla


def direct(call, points, mode, build_id, depart=""):
    """Return (encoded shape, ordered edges) for every leg of a binary route."""
    v = _bindings()
    options = v.Options(
        action=v.OptionsAction.route,
        format=v.OptionsFormat.pbf,
        costing_type=v.CostingType.auto_ if mode == "auto" else getattr(v.CostingType, mode),
        locations=[v.Location(ll=v.LatLng(lat=y, lng=x)) for x, y in points],
        directions_type=v.DirectionsType.none,
        pbf_field_selector=v.PbfFieldSelector(trip=True, directions=True),
    )
    if depart:
        options.date_time_type = v.OptionsDateTimeType.depart_at
        options.date_time = depart
    data = call("route", v.Api(options=options).SerializeToString())
    try:
        api = v.Api.FromString(data)
    except Exception as exc:
        raise ValhallaError("Invalid Protobuf route response") from exc
    if api.info and api.info.errors:
        error = api.info.errors[0]
        kind = NoRoute if error.code in lookup.NO_ROUTE else ValhallaError
        raise kind(f"route: {error.description}")
    if not api.trip or not api.trip.routes or len(api.trip.routes[0].legs) != len(points) - 1:
        raise ValhallaError("Incomplete Protobuf route response")
    legs = []
    for leg in api.trip.routes[0].legs:
        lookup.check_build(leg.osm_changeset, build_id)
        edges = []
        for node in leg.node[:-1]:  # The destination has no outgoing edge.
            e = node.edge
            if not e or not e.way_id:
                raise ValhallaError("Missing way ID on Protobuf route edge")
            edges.append(Edge(e.id, e.way_id, e.source_along_edge, e.target_along_edge))
        if not edges or not leg.shape:
            raise ValhallaError("Missing edges or shape in Protobuf route")
        legs.append((leg.shape, edges))
    return legs


def retrace(call, shape, mode, build_id):
    edges = []
    count = 0
    for piece in lookup.trace_pieces(call, shape, mode, build_id, details=True):
        count += 1
        for i, e in enumerate(piece):
            if "id" not in e or not e.get("way_id"):
                raise ValhallaError("Missing edge or way ID in trace_attributes")
            edge = Edge(
                e["id"],
                e["way_id"],
                e.get("source_percent_along", 0),
                e.get("target_percent_along", 1),
            )
            # A chunk boundary may lie inside a directed edge.
            if i == 0 and edges and edges[-1].id == edge.id:
                edge = edge._replace(start=edges.pop().start)
            edges.append(edge)
    return edges, count


def difference(path, traced, by_way):
    """Compare visits in order. An internal edit takes precedence over an end edit."""

    def describe(edge):
        if edge is None:
            return None
        segment, source, start, end = by_way[edge.way_id]
        return {
            "edge_id": edge.id,
            "way_id": edge.way_id,
            "segment_id": segment,
            "source": source,
            "way_on_segment": [start, end],
            "travel_on_edge": [edge.start, edge.end],
        }

    def visits(edges):
        return [key for key, _ in groupby(by_way[e.way_id][:2] for e in edges)]

    for index, (a, b) in enumerate(zip_longest(path, traced)):
        if a is not None and b is not None and a[:2] == b[:2]:
            continue
        left, right = visits(path), visits(traced)
        kind = "same_segments"
        if left != right:
            kind = "endpoint"
            changes = SequenceMatcher(None, left, right, autojunk=False).get_opcodes()
            if not any(op == "equal" for op, *_ in changes) or any(
                op != "equal" and i > 0 and j < len(left) and x > 0 and y < len(right)
                for op, i, j, x, y in changes
            ):
                kind = "interior"
        return {"kind": kind, "index": index, "direct": describe(a), "trace": describe(b)}
    return {"kind": "same_edges"}


def check(call, way_map, trips):
    """Check CSV trips on one service, sharing a single Parquet lookup."""
    _bindings()  # Exclude the one-time import from the timings.
    pairs = {}
    results = {}
    counts = Counter()
    timings = {"direct": [], "json": [], "trace": [], "json_plus_trace": []}
    with lookup.open_map(way_map) as mapping:
        for t in trips:
            points = [t.start, t.end]
            counts["direct"] += 1
            before = perf_counter()
            try:
                [(shape, path)] = direct(call, points, t.mode, mapping.build_id, t.depart)
            except NoRoute:
                path = None
            direct_time = perf_counter() - before
            options = {"date_time": {"type": 1, "value": t.depart}} if t.depart else {}
            counts["json"] += 1
            before = perf_counter()
            try:
                route = lookup.route(call, None, points, t.mode, directions_type="none", **options)
            except NoRoute:
                results[t.id] = {"kind": "direct_only" if path else "no_route"}
                continue
            json_time = perf_counter() - before
            if not path:
                results[t.id] = {"kind": "json_only"}
                continue
            before = perf_counter()
            traced, pieces = retrace(call, shape, t.mode, mapping.build_id)
            trace_time = perf_counter() - before
            timings["direct"].append(direct_time)
            timings["json"].append(json_time)
            timings["trace"].append(trace_time)
            timings["json_plus_trace"].append(json_time + trace_time)
            counts["trace"] += pieces
            pairs[t.id] = (path, traced, route["trip"]["legs"][0]["shape"] == shape)
        wanted = {
            e.way_id
            for path, traced, _ in pairs.values()
            for edges in (path, traced)
            for e in edges
        }
        by_way = {r[0]: r[1:] for r in mapping.read(wanted, details=True)}
        if missing := wanted - by_way.keys():
            raise ValhallaError(f"{len(missing)} way id(s) are not in {mapping.description}")
    for key, (path, traced, same) in pairs.items():
        results[key] = {**difference(path, traced, by_way), "same_json_shape": same}
    return {
        "build_id": mapping.build_id,
        "counts": dict(Counter(r["kind"] for r in results.values())),
        "requests": dict(counts),
        "median_ms": {k: round(1000 * median(ts), 2) for k, ts in timings.items() if ts},
        "trips": results,
    }
