"""Get the original segment ids back for a Valhalla route.

Valhalla's route response has no way ids, so this asks `trace_attributes` about the route's own
shape and joins the way ids to way_map.parquet.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

import duckdb

Call = Callable[[str, dict], dict]


class ValhallaError(RuntimeError):
    pass


class NoRoute(ValhallaError):
    """Valhalla understood the request, but there is no way to get there."""


# https://valhalla.github.io/valhalla/api/turn-by-turn/api-reference/#http-status-codes-and-conditions
NO_ROUTE = {170, 171, 442}


def http(url: str) -> Call:
    def call(action: str, body: dict) -> dict:
        req = urllib.request.Request(
            f"{url.rstrip('/')}/{action}",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            text = exc.read().decode(errors="replace")
            try:
                kind = NoRoute if json.loads(text)["error_code"] in NO_ROUTE else ValhallaError
            except (ValueError, KeyError, TypeError):
                kind = ValhallaError
            raise kind(f"{action}: {text}") from exc
        except urllib.error.URLError as exc:
            raise ValhallaError(f"cannot reach Valhalla at {url}: {exc.reason}") from exc

    return call


def ways(call: Call, route: dict, costing: str = "auto") -> list[int]:
    """The way ids a /route response travels, in order."""
    way_ids: list[int] = []
    for leg in route["trip"]["legs"]:
        trace = call(
            "trace_attributes",
            {
                "encoded_polyline": leg["shape"],
                "costing": costing,
                "shape_match": "walk_or_snap",
                "filters": {"attributes": ["edge.way_id"], "action": "include"},
            },
        )
        way_ids += [edge["way_id"] for edge in trace["edges"]]
    return way_ids


def segments(call: Call, way_map: Path, route: dict, costing: str = "auto") -> list[dict]:
    """The segments a /route response travels, in order, with their original ids."""
    way_ids = ways(call, route, costing)
    if not way_ids:
        return []
    rows = duckdb.execute(
        "SELECT way_id, segment_id, source, from_frac, to_frac FROM read_parquet(?) "
        "WHERE list_contains(?::BIGINT[], way_id)",
        [str(way_map), sorted(set(way_ids))],
    ).fetchall()
    by_way = {r[0]: r[1:] for r in rows}
    if unknown := set(way_ids) - by_way.keys():
        raise ValhallaError(
            f"{len(unknown)} way id(s) are not in {way_map}. Were the tiles built from it?"
        )
    result: list[dict] = []
    for way_id in way_ids:
        segment_id, source, start, end = by_way[way_id]
        last = result[-1] if result else None
        if last and (last["id"], last["source"]) == (segment_id, source):
            last["between"] = [min(last["between"][0], start), max(last["between"][1], end)]
        else:
            result.append({"id": segment_id, "source": source, "between": [start, end]})
    return result


def route(call: Call, way_map: Path, points: list[tuple[float, float]], costing: str = "auto",
          **request) -> dict:  # fmt: skip
    """Travel through (lon, lat) points. Returns Valhalla's response plus `segments`.

    Anything in `request` is passed to Valhalla, for example costing_options or date_time.
    """
    body = {"locations": [{"lon": x, "lat": y} for x, y in points], "costing": costing, **request}
    response = call("route", body)
    return {**response, "segments": segments(call, way_map, response, costing)}
