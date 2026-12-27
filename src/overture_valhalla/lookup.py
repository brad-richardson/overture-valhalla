"""Get the original segment ids back for a Valhalla route.

Valhalla's JSON route response has no way IDs, so this asks `trace_attributes` about the route's own
shape and joins the way IDs to a build or its sorted way_map.parquet export.
"""

from __future__ import annotations

import itertools
import json
import math
import urllib.error
import urllib.request
from bisect import bisect_left
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

import duckdb

from . import manifest, records
from .sql import literal

Call = Callable[[str, dict | bytes], dict | bytes]


class ValhallaError(RuntimeError):
    pass


class NoRoute(ValhallaError):
    """Valhalla understood the request, but there is no way to get there."""


# https://valhalla.github.io/valhalla/api/turn-by-turn/api-reference/#http-status-codes-and-conditions
NO_ROUTE = {170, 171, 442}
HINTS = {
    125: ". Use auto, truck, bus, bicycle, pedestrian, motorcycle or motor_scooter",
    171: ". Points are longitude first, then latitude, and must be inside the area you built",
}
# trace_attributes refuses a shape over 200 km or 16,000 points unless the server allows more, so a
# longer route is asked about in pieces this size.
PIECE_KM = 100
PIECE_POINTS = 4000


def http(url: str) -> Call:
    def call(action: str, body: dict | bytes) -> dict | bytes:
        binary = isinstance(body, bytes)
        req = urllib.request.Request(
            f"{url.rstrip('/')}/{action}",
            data=body if binary else json.dumps(body).encode(),
            headers={"Content-Type": "application/x-protobuf" if binary else "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read() if binary else json.load(resp)
        except urllib.error.HTTPError as exc:
            data = exc.read()
            text = data.decode(errors="replace")
            try:
                reply = json.loads(text)
                code, text = reply["error_code"], reply["error"]
            except (ValueError, KeyError, TypeError):
                # Stock Valhalla also labels binary Api.info errors as JSON.
                if binary:
                    return data
                code = None
            kind = NoRoute if code in NO_ROUTE else ValhallaError
            raise kind(f"{action}: {text}{HINTS.get(code, '')}") from exc
        except urllib.error.URLError as exc:
            raise ValhallaError(
                f"cannot reach Valhalla at {url}: {exc.reason}. Is it running? See `docker compose ps -a`"
            ) from exc

    return call


# Avoid the cost of checking row group ranges on short trips. The bulk join
# is worthwhile for thousands of IDs when the exact filter can't skip groups.
BULK_IDS = 4096


def _build(folder: Path) -> dict:
    try:
        data = json.loads((folder / "manifest.json").read_text())
        if type(data["build_id"]) is not int or not isinstance(data["files"], dict):
            raise ValueError
        if not records.compatible(data):
            raise ValueError
        if data["format"] == records.FORMAT:
            ways = {k for k in data["files"] if k.startswith("ways.")}
            if ways != {f"ways.{i:04}.parquet" for i in range(len(ways))}:
                raise ValueError
        return data
    except (ValueError, OSError, KeyError, TypeError) as exc:
        raise ValhallaError(f"Invalid or incomplete build in {folder}") from exc


class WayMap:
    """One connection for the build ID check and the subsequent attribution query."""

    def __init__(self, con, path: Path | str, description: str):
        self.con, self.description = con, description
        self.folder = None
        expected = None
        if isinstance(path, Path):
            if path.is_dir() or path.name == "manifest.json":
                folder = path if path.is_dir() else path.parent
                data = _build(folder)
                if data["format"] == records.FORMAT:
                    self.build_id = data["build_id"]
                    self.folder = folder
                    self.files = {k: v for k, v in data["files"].items() if k.startswith("ways.")}
                    return
                expected = data["build_id"]
                path = folder / "way_map.parquet"
            path = literal(path)
        self.path = path
        rows = con.execute(
            "SELECT value FROM parquet_kv_metadata(?) WHERE key = 'ov_build_id'", [path]
        ).fetchall()
        if len(rows) != 1:
            raise ValhallaError(
                f"No build ID in {description}. Rebuild the inputs and tiles or use --no-segments."
            )
        try:
            self.build_id = int(rows[0][0])
        except (ValueError, TypeError) as exc:
            raise ValhallaError(f"Invalid build ID in {description}") from exc
        if expected is not None and self.build_id != expected:
            raise ValhallaError(f"Way map does not match {description}")

    def _parts(self, ids: list[int]) -> list[str]:
        """Read only the disjoint ID ranges needed. Immutable worker files predate the build ID."""
        n = len(self.files)
        if not n:
            return []
        parts = {(way - 1) // (records.MAX_WAY_ID // n) for way in ids}
        paths = []
        for index in sorted(parts):
            if not 0 <= index < n:
                continue
            path = self.folder / f"ways.{index:04}.parquet"
            if not path.is_file() or manifest.digest(path) != self.files[path.name]:
                raise ValhallaError(f"{path} does not match the build manifest")
            paths.append(literal(path))
        return paths

    def _can_skip(self, ids: list[int]) -> bool:
        """Does any way ID range in the footer contain none of the sorted IDs?"""
        ranges = self.con.execute(
            """SELECT try_cast(stats_min_value AS BIGINT), try_cast(stats_max_value AS BIGINT)
               FROM parquet_metadata(?) WHERE path_in_schema = 'way_id'""",
            [self.path],
        ).fetchall()
        for low, high in ranges:
            if low is not None and high is not None:
                i = bisect_left(ids, low)
                if i == len(ids) or ids[i] > high:
                    return True
        return False

    def read(self, wanted: set[int], *, details: bool) -> list[tuple]:
        if not wanted:
            return []
        ids = sorted(wanted)
        paths = self._parts(ids) if self.folder else self.path
        if not paths:
            return []
        columns = records.MAPPING if details else "way_id, segment_id"
        # DuckDB can push an exact list into the Parquet scan. A semi join is
        # faster for dense batches but its min/max filter can fetch unrelated groups.
        lookup = "WHERE list_contains(?::BIGINT[], way_id)"
        if len(ids) >= BULK_IDS and (self.folder or not self._can_skip(ids)):
            lookup = "SEMI JOIN (SELECT unnest(?::BIGINT[]) AS way_id) USING (way_id)"
        return self.con.execute(
            f"SELECT {columns} FROM read_parquet(?, hive_partitioning=false) {lookup}",
            [paths, ids],
        ).fetchall()


@contextmanager
def open_map(way_map: Path | str):
    """Keep HTTP metadata only for this lookup. Preserve literal local filenames."""
    remote = isinstance(way_map, str) and way_map.startswith(("http://", "https://"))
    description = "the remote way map" if remote else str(way_map)
    try:
        if remote:
            # An immutable URL identifies one build. A fresh connection per operation
            # keeps the HTTP cache and any URL parameters out of later requests.
            with duckdb.connect(config={"enable_http_metadata_cache": True}) as con:
                yield WayMap(con, way_map, description)
        else:
            with duckdb.cursor() as con:
                yield WayMap(con, Path(way_map), description)
    except duckdb.Error as exc:
        if remote:
            raise ValhallaError(
                "Cannot read the remote way map. Check the URL, HTTP range support and DuckDB httpfs."
            ) from None
        raise ValhallaError(f"Cannot read {description}: {exc}") from exc


def map_id(way_map: Path | str) -> int:
    """Read only the file metadata. The map may be large and can be copied on its own."""
    with open_map(way_map) as mapping:
        return mapping.build_id


def ways(
    call: Call, route: dict, costing: str = "auto", *, build_id: int | None = None
) -> list[int]:
    """The way ids a /route response travels, in order."""
    ids = (
        edge["way_id"]
        for leg in route["trip"]["legs"]
        for piece in trace_pieces(call, leg["shape"], costing, build_id)
        for edge in piece
    )
    return [way_id for way_id, _ in itertools.groupby(ids)]


def check_build(actual, expected: int) -> None:
    if actual != expected:
        raise ValhallaError(
            f"Tile build ID {actual if actual is not None else 'missing'} does not match "
            f"way map build ID {expected}. Use the matching --way-map or --no-segments."
        )


def trace_pieces(call: Call, shape: str, costing: str, build_id: int | None, *, details=False):
    """Verify every chunk, including a route that spans a service restart."""
    attributes = ["edge.way_id", "osm_changeset"]
    if details:
        attributes.extend(["edge.id", "edge.length"])
    for piece in _pieces(_decode(shape)):
        trace = call(
            "trace_attributes",
            {
                "shape": [{"lon": x, "lat": y} for x, y in piece],
                "costing": costing,
                "shape_match": "walk_or_snap",
                "filters": {"attributes": attributes, "action": "include"},
            },
        )
        if build_id is not None:
            check_build(trace.get("osm_changeset"), build_id)
        if not trace.get("edges"):
            raise ValhallaError("trace_attributes returned no edges")
        yield trace["edges"]


def _decode(shape: str) -> list[tuple[float, float]]:
    """Valhalla's encoded polyline, 6 decimal places, as (lon, lat) points."""
    points, value, shift, pair = [], 0, 0, []
    lat = lon = 0
    for char in shape:
        byte = ord(char) - 63
        value |= (byte & 0x1F) << shift
        shift += 5
        if byte >= 0x20:
            continue
        pair.append(~(value >> 1) if value & 1 else value >> 1)
        value = shift = 0
        if len(pair) == 2:
            lat, lon = lat + pair[0], lon + pair[1]
            points.append((lon / 1e6, lat / 1e6))
            pair = []
    return points


def geojson(response: dict) -> dict:
    """A /route response as GeoJSON: a line for each leg, and a point for each instruction."""
    features = []
    for leg in response["trip"]["legs"]:
        line = _decode(leg["shape"])
        features.append({"type": "Feature", "properties": leg["summary"],
                         "geometry": {"type": "LineString", "coordinates": line}})  # fmt: skip
        for m in leg["maneuvers"]:
            features.append({"type": "Feature", "properties": {"instruction": m["instruction"]},
                             "geometry": {"type": "Point",
                                          "coordinates": line[m["begin_shape_index"]]}})  # fmt: skip
    return {"type": "FeatureCollection", "features": features}


def _pieces(points: list[tuple[float, float]]) -> list[list[tuple[float, float]]]:
    """Cut a line into pieces of at most PIECE_KM and PIECE_POINTS, each starting where the last
    ended."""
    pieces, piece, km = [], points[:1], 0.0
    for a, b in itertools.pairwise(points):
        step = 6371 * math.hypot(math.radians(b[0] - a[0]) * math.cos(math.radians(a[1])),
                                 math.radians(b[1] - a[1]))  # fmt: skip
        if len(piece) > 1 and (km + step > PIECE_KM or len(piece) >= PIECE_POINTS):
            pieces.append(piece)
            piece, km = [a], 0.0
        piece.append(b)
        km += step
    return [*pieces, piece]


def segments(call: Call, way_map: Path | str, route: dict, costing: str = "auto") -> list[dict]:
    """The segments a /route response travels, in order, with their original ids."""
    with open_map(way_map) as mapping:
        way_ids = ways(call, route, costing, build_id=mapping.build_id)
        rows = mapping.read(set(way_ids), details=True)
    by_way = {r[0]: r[1:] for r in rows}
    if unknown := set(way_ids) - by_way.keys():
        raise ValhallaError(
            f"{len(unknown)} way id(s) are not in {mapping.description}. Were the tiles built from it?"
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


def route(call: Call, way_map: Path | str | None, points: list[tuple[float, float]], costing: str = "auto",
          **request) -> dict:  # fmt: skip
    """Travel through (lon, lat) points. Returns Valhalla's response plus `segments`.

    Pass None for way_map to skip segment attribution and the trace request.
    Anything in `request` is passed to Valhalla, for example costing_options or date_time.
    """
    body = {"locations": [{"lon": x, "lat": y} for x, y in points], "costing": costing, **request}
    response = call("route", body)
    if way_map is None:
        return response
    return {**response, "segments": segments(call, way_map, response, costing)}
