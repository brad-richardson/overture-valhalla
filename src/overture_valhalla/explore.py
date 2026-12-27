"""A local map of the roads given to the tile writer and the routes Valhalla returns."""

import json
import math
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock

import duckdb

from .compare import BIT
from .lookup import Call, NoRoute, ValhallaError, _decode, map_id, route, segments
from .rules import (
    MAX_AXLES,
    MAX_HEIGHT,
    MAX_LENGTH,
    MAX_WEIGHT,
    MAX_WIDTH,
    TIMED_DENIED,
    TIMED_DESTINATION,
)
from .runtime import build_image, serve
from .sql import literal

# At low zoom show major roads first and tell the reader to zoom in for the rest.
LIMIT = 2500
READ = """read_csv(?, delim='\t', header=true, quote='', escape='', all_varchar=true, hive_partitioning=false)"""


class Network:
    """Keep a local copy of the selected extract for the lifetime of the explorer."""

    def __init__(self, con, folder: Path, call: Call):
        self.con, self.call = con, call
        self.mapping = folder / "way_map.parquet"
        self.build_id = map_id(self.mapping)

        def files(name):
            return sorted(literal(f) for f in folder.glob(f"{name}.*.tsv"))

        # Within each part, waynodes runs in the same order as ways. Each new way
        # starts at shape_index 0. Preserve input order even on a parallel scan.
        con.execute(
            f"""CREATE TABLE roads AS
                WITH vertices AS (
                    SELECT sum((shape_index='0')::INT) OVER (ORDER BY ordinality) AS i,
                           shape_index::INT AS k, lon::DOUBLE AS x, lat::DOUBLE AS y
                    FROM {READ} WITH ORDINALITY),
                lines AS (
                    SELECT i, list([x, y] ORDER BY k) AS points, min(x) AS west, max(x) AS east,
                           min(y) AS south, max(y) AS north FROM vertices GROUP BY i),
                ways AS (SELECT * EXCLUDE (way_id), way_id::BIGINT AS way_id
                         FROM {READ} WITH ORDINALITY)
                SELECT lines.*, ways.*, m.segment_id, m.source, m.from_frac, m.to_frac
                FROM ways JOIN lines ON i=ways.ordinality
                JOIN read_parquet(?, hive_partitioning=false) m USING(way_id)""",
            [files("waynodes"), files("ways"), literal(self.mapping)],
        )
        self.bounds = con.execute(
            "SELECT min(west), min(south), max(east), max(north) FROM roads"
        ).fetchone()
        if self.bounds[0] is None:
            raise ValhallaError(f"No roads to draw in {folder}")
        for name in ("access", "speeds", "restrictions"):
            con.execute(f"CREATE TABLE {name} AS FROM {READ}", [files(name)])

    def roads(self, bounds):
        west, south, east, north = bounds
        rows = self.con.execute(
            """SELECT segment_id, coalesce(name, ref), road_class::INT, points FROM roads
               WHERE east >= ? AND north >= ? AND west <= ? AND south <= ?
               ORDER BY road_class, way_id LIMIT ?""",
            [west, south, east, north, LIMIT + 1],
        ).fetchall()
        return {"roads": rows[:LIMIT], "limited": len(rows) > LIMIT}

    def trip(self, points, mode):
        # Preserve an unroutable result on one side. A failed trace or mismatched
        # build is a lookup error, never evidence that a road was disconnected.
        try:
            found = route(self.call, None, points, mode)
        except NoRoute as exc:
            return {"unreachable": str(exc)}
        traced = segments(self.call, self.mapping, found, mode)
        summary = found["trip"]["summary"]
        return {
            "seconds": summary["time"],
            "km": summary["length"],
            "line": _decode(found["trip"]["legs"][0]["shape"]),
            "segments": [s["id"] for s in traced],
        }

    def inspect(self, segment, mode):
        rows = self.con.execute(
            "FROM roads WHERE segment_id=? ORDER BY from_frac", [segment]
        ).fetchall()
        columns = [c[0] for c in self.con.description]
        return [self._part(dict(zip(columns, row)), mode) for row in rows]

    def _part(self, road, mode):
        bit = BIT[mode]
        way = [str(road["way_id"])]
        access = [bool(int(road[f"modes_{d}"]) & bit) for d in ("forward", "backward")]
        direction = {(True, True): "Both directions", (False, False): "Closed",
                     (True, False): "Forward only", (False, True): "Backward only"}  # fmt: skip
        notes = [direction[tuple(access)]]
        if road["destination_truck" if mode == "truck" else "destination"] == "1":
            notes.append("Destination only")
        if mode in ("auto", "bus", "truck"):
            if road["speed_forward"] == road["speed_backward"] == "0" and road["speed"] != "0":
                notes.append(f"Default road speed {road['speed']} km/h")
            for d in ("forward", "backward"):
                if (speed := road[f"speed_{d}"]) != "0":
                    notes.append(f"Road speed {d} {speed} km/h")
                if mode == "truck" and (speed := road[f"truck_{d}"]) != "0":
                    notes.append(f"Truck speed {d} {speed} km/h")
            for speed, during in self.con.execute(
                "SELECT kmh, during FROM speeds WHERE way_id=?", way
            ).fetchall():
                notes.append(f"Road speed {speed} km/h during {during}")
        for kind, value, d, exempt, during in self.con.execute(
            """SELECT type, value, direction, except_destination, during FROM access
               WHERE way_id=? AND modes::INT & ? > 0""",
            [*way, bit],
        ).fetchall():
            rule = _limit(int(kind), int(value), during)
            if int(d):
                rule += " forward" if d == "1" else " backward"
            if exempt == "1":
                rule += " except to reach a destination"
            notes.append(rule)
        turns = self.con.execute(
            "SELECT count(*) FROM restrictions WHERE from_way=? AND modes::INT & ? > 0",
            [*way, bit],
        ).fetchone()[0]
        if turns:
            notes.append(f"Turn restrictions starting here · {turns}")
        return {
            "name": road["name"] or road["ref"],
            "source": road["source"],
            "between": [road["from_frac"], road["to_frac"]],
            "line": road["points"],
            "notes": notes,
        }


def _limit(kind, value, during):
    if kind == MAX_AXLES:
        return f"Maximum {value} axles"
    if kind == MAX_WEIGHT:
        # The writer expects short tons in some countries and metric tonnes elsewhere.
        return f"Weight limit {value / 100:g} (local ton units)"
    if kind in (TIMED_DENIED, TIMED_DESTINATION):
        return ("Closed" if kind == TIMED_DENIED else "Destination only") + f" during {during}"
    dimension = {MAX_HEIGHT: "height", MAX_WIDTH: "width", MAX_LENGTH: "length"}
    return f"Maximum {dimension[kind]} {value / 100:g} m"


def _point(point):
    return (
        isinstance(point, list)
        and len(point) == 2
        and all(
            type(x) in (int, float) and -limit <= x <= limit for x, limit in zip(point, [180, 90])
        )
    )


def query(networks, path, body):
    if isinstance(body, dict):
        if path == "/roads":
            bounds, layer = body.get("bounds"), body.get("layer")
            if (
                type(layer) is int
                and 0 <= layer < len(networks)
                and isinstance(bounds, list)
                and len(bounds) == 4
                and all(type(x) in (int, float) and math.isfinite(x) for x in bounds)
            ):
                return networks[layer].roads(bounds)
        mode = body.get("mode")
        if isinstance(mode, str) and mode in BIT:
            segment = body.get("segment")
            if path == "/inspect" and isinstance(segment, str):
                return [n.inspect(segment, mode) for n in networks]
            points = body.get("points")
            if (
                path == "/route"
                and isinstance(points, list)
                and len(points) == 2
                and all(map(_point, points))
            ):
                return [n.trip(points, mode) for n in networks]
    raise ValueError("Check the map coordinates, mode and segment.")


def server(networks, port):
    page = Path(__file__).with_name("explore.html").read_text(encoding="utf-8")
    info = [{"id": n.build_id, "bounds": n.bounds} for n in networks]
    html = page.replace("__BUILDS__", json.dumps(info)).encode()
    lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(30)

        def _ok(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != host or self.headers.get("Origin") not in (
                None,
                f"http://{host}",
            ):
                self.send_error(403)
                return False
            return True

        def _send(self, data, status=200):
            kind = "text/html" if data is html else "application/json"
            content = data if data is html else json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            if self._ok():
                if self.path == "/":
                    self._send(html)
                else:
                    self.send_error(404)

        def do_POST(self):
            if not self._ok():
                return
            try:
                n = int(self.headers.get("Content-Length", 0))
                if self.headers.get_content_type() != "application/json" or not 0 < n <= 8192:
                    raise ValueError("Send a small JSON object.")
                body = json.loads(self.rfile.read(n))
                with lock:
                    result = query(networks, self.path, body)
                self._send(result)
            except (ValueError, RecursionError, OverflowError) as exc:
                self._send({"error": str(exc)}, 400)
            except (OSError, ValhallaError, duckdb.Error) as exc:
                self._send({"error": str(exc)}, 502)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def run(folders: list[Path], port: int):
    for folder in folders:
        map_id(folder / "way_map.parquet")
    if not 0 <= port <= 65535:
        raise ValhallaError("Choose a port between 0 and 65535.")
    print("Preparing the tile builder...", flush=True)
    build_image()
    with ExitStack() as stack:
        networks = []
        for folder in folders:
            print(f"Building tiles and loading roads from {folder}...", flush=True)
            call = stack.enter_context(serve(folder))
            con = stack.enter_context(duckdb.connect())
            try:
                networks.append(Network(con, folder, call))
            except duckdb.Error as exc:
                raise ValhallaError(f"Could not load roads from {folder}: {exc}") from exc
        app = stack.enter_context(server(networks, port))
        print(f"Open http://127.0.0.1:{app.server_port}/ · Ctrl+C to stop", flush=True)
        try:
            app.serve_forever()
        except KeyboardInterrupt:
            pass
