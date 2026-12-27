"""Validate Overture-schema sources and turn them into files Valhalla's tile builder can use."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import tempfile
import time
import tomllib
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from functools import partial
from multiprocessing import get_context
from pathlib import Path

import duckdb

from . import admins, checkpoint, manifest, points, records, roundabouts
from .graph import CLASSES, WGS84_A, WGS84_E2, Batch, Options, connect, flatten
from .rust import VERSION, Rust
from .schema import REQUIRED, USED, columns, problem
from .sql import literal, quote

PART = 100_000  # segments flattened by one process at a time
BATCH = 5_000
MAX_WAY_ID = records.MAX_WAY_ID  # Valhalla keeps way ids in 32 bits in places
# Node ids: a connector's is a hash of its id, from 1 to CONNECTOR_NODES. Vertices that become nodes
# count up from above that, 2**40 for each part. Both stay below 2**63, leaving Valhalla room above.
CONNECTOR_NODES = 2**62


def cores() -> int:
    """The cores this process may use, which taskset or a container can limit."""
    if hasattr(os, "process_cpu_count"):  # Python 3.13
        return os.process_cpu_count() or 1
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


TYPES = ("segment", "overlay", "infrastructure", "division_area", "division")
FIXED = ("geometry", "connectors", "subtype")  # what an overlay cannot change
# Checked in SQL, the first two because nearly every row has its own value.
IN_SQL = ("id", "connectors", "subtype")


class SchemaError(ValueError):
    """Input does not follow the parts of the Overture schema we rely on."""


class Laps:
    """Seconds each stage of a build took, to see where the time goes in a large one."""

    def __init__(self) -> None:
        self.seconds: dict[str, float] = {}
        self._last = time.monotonic()

    def __call__(self, stage: str) -> None:
        now = time.monotonic()
        self.seconds[stage] = round(now - self._last, 1)
        self._last = now


def _relation(src: dict, base: Path) -> str:
    if ("path" in src) == ("query" in src):
        raise SchemaError(f"source {src.get('name')!r}: give exactly one of 'path' or 'query'")
    if "query" in src:
        return f"({src['query']})"
    path = src["path"]
    if "://" not in path and not Path(path).is_absolute():
        path = str(Path(literal(base)) / path)
    return f"read_parquet({quote(path)})"


def _name(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _read(con, src: dict, base: Path, known: tuple[str, ...]) -> tuple[str, dict[str, str]]:
    """A query for a source with its `columns` renamed, and its column types by name."""

    def describe(rel: str) -> dict[str, str]:
        return {r[0]: r[1] for r in con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()}

    rel = _relation(src, base)
    present = describe(rel)
    if not (mapping := src.get("columns")):
        return rel, present
    if unknown := set(mapping) - set(known):
        raise SchemaError(
            f"{src['name']}: columns: {', '.join(sorted(unknown))} is not something we read. "
            f"Choose from {', '.join(known)}"
        )
    # Each is the name of a column, or else a DuckDB expression.
    exprs = {k: _name(v) if v in present else f"({v})" for k, v in mapping.items()}
    keep = ", ".join(_name(c) for c in present if c not in mapping)
    made = ", ".join(f"{expr} AS {_name(column)}" for column, expr in exprs.items())
    rel = f"(SELECT {', '.join(filter(None, (keep, made)))} FROM {rel} AS original)"
    return rel, describe(rel)


def _absent(value):
    """Overture leaves out what is not there, where DuckDB has nulls."""
    if isinstance(value, dict):
        return {k: _absent(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_absent(v) for v in value]
    return value


def _invalid(con, table: str, label: str, found: list[str]) -> list[str]:
    """Check each different value in a source once against Overture's models."""
    errors = []
    for column in found:
        # An empty list says the same as no list. In an overlay it clears the column.
        empty = f"AND len({column}) > 0" if columns()[column].endswith("[]") else ""
        cur = con.execute(
            f"SELECT {column}, count(*), min(id) FROM {table} WHERE {column} IS NOT NULL {empty} "
            f"GROUP BY {column}"
        )
        wrong: dict[str, list] = {}  # message -> [rows, id of one]
        while batch := cur.fetchmany(BATCH):
            for value, n, example in batch:
                if message := problem(column, _absent(value)):
                    seen = wrong.setdefault(message, [0, example])
                    seen[0] += n
        most = sorted(wrong.items(), key=lambda x: -x[1][0])
        errors += [
            f"{label}: {n} row(s) with a bad {column}, such as {example!r}: {message}"
            for message, (n, example) in most[:3]
        ]
        if len(most) > 3:
            errors.append(f"{label}: {len(most) - 3} more kinds of bad {column}")
    return errors


# Each check counts bad rows.
CHECKS = {
    "row(s) without an id or geometry": "id IS NULL OR id = '' OR geometry IS NULL",
    "row(s) whose geometry is not LINESTRING": "ST_GeometryType(geometry)::VARCHAR <> 'LINESTRING'",
    "row(s) with coordinates outside longitude/latitude range": "ST_XMin(geometry) < -180 OR "
    "ST_XMax(geometry) > 180 OR ST_YMin(geometry) < -90 OR ST_YMax(geometry) > 90",
    "row(s) with a subtype other than road, water or rail": "subtype NOT IN ('road', 'water', "
    "'rail')",
    "road(s) without a class from the schema": "subtype = 'road' AND "
    f"coalesce(class, '') NOT IN ({', '.join(map(quote, CLASSES))})",
    "segment(s) without connectors": "subtype <> 'rail' AND coalesce(len(connectors), 0) = 0",
    "segment(s) with a connector that has no id, or no `at` between 0 and 1": "subtype <> 'rail' AND "
    "len(list_filter(connectors, lambda c: c.connector_id IS NULL OR c.connector_id = '' "
    'OR NOT coalesce(c."at" BETWEEN 0 AND 1, false))) > 0',
}


def _load_points(con, rank: int, src: dict, base: Path) -> list[str]:
    """Create src_<rank> with the infrastructure points we use. Returns the problems found."""
    label = src["name"]
    try:
        rel, present = _read(con, src, base, ("id", "class", "geometry", "names", "source_tags"))
        if missing := {"class", "geometry"} - set(present):
            return [f"{label}: missing required column(s): {', '.join(sorted(missing))}"]
        key = "id" if "id" in present else "NULL"
        tags = "source_tags" if "source_tags" in present else "NULL"
        name = 'names."primary"' if "names" in present else "NULL"
        con.execute(
            f"""CREATE TEMP TABLE src_{rank} AS
                SELECT class AS kind, ST_X(geometry) AS x, ST_Y(geometry) AS y,
                       {tags}::MAP(VARCHAR, VARCHAR) AS tags, {name}::VARCHAR AS name,
                       {key}::VARCHAR AS point_id
                FROM {rel} WHERE class IN ({", ".join(map(quote, points.CLASSES))})
                AND ST_GeometryType(geometry)::VARCHAR = 'POINT'"""
        )
    except duckdb.Error as exc:
        return [f"{label}: cannot read source: {exc}"]
    return []


def _load_divisions(con, rank: int, src: dict, base: Path) -> list[str]:
    """Create src_<rank> from Overture's division_area or division rows. Returns the problems found."""
    label, kind = src["name"], src["type"]
    if kind == "division_area":
        need = ("division_id", "subtype", "country", "geometry")
        known = (*need, "region", "names", "is_territorial")
    else:
        need = known = ("id", "norms")
    try:
        rel, present = _read(con, src, base, known)
        if missing := set(need) - set(present):
            return [f"{label}: missing required column(s): {', '.join(sorted(missing))}"]
        if kind == "division":
            select = "id, norms.driving_side::VARCHAR AS driving_side"
            where = "norms.driving_side IS NOT NULL"
        else:
            region = "region" if "region" in present else "NULL"
            name = 'names."primary"' if "names" in present else "NULL"
            name_en = "names.common['en']" if "names" in present else "NULL"
            territorial = "is_territorial" if "is_territorial" in present else "false"
            select = f"""division_id, subtype, country, {region}::VARCHAR AS region,
                         {name}::VARCHAR AS name, {name_en}::VARCHAR AS name_en,
                         {territorial}::BOOLEAN AS is_territorial, geometry"""
            where = f"subtype IN ({', '.join(map(quote, admins.LEVELS))})"
        con.execute(f"CREATE TEMP TABLE src_{rank} AS SELECT {select} FROM {rel} WHERE {where}")
    except duckdb.Error as exc:
        return [f"{label}: cannot read source: {exc}"]
    return []


# graph.py's _metres, in SQL.
_METRES = f"""CREATE OR REPLACE TEMP MACRO wgs84_w(lat0, lat1) AS
                1 - {WGS84_E2} * sin(radians((lat0 + lat1) / 2)) ** 2;
              CREATE OR REPLACE TEMP MACRO metres(lon0, lat0, lon1, lat1) AS
                sqrt((radians(lon1 - lon0) * cos(radians((lat0 + lat1) / 2))) ** 2
                     + (radians(lat1 - lat0) * {1 - WGS84_E2} / wgs84_w(lat0, lat1)) ** 2)
                * {WGS84_A} / sqrt(wgs84_w(lat0, lat1))"""


def _vertices(table: str, where: str = "true") -> str:
    """Every vertex of the segments in `table`, with its length fraction measured as graph.py does."""
    return f"""(
        SELECT id, i, n, x, y, round(x, 7) AS kx, round(y, 7) AS ky,
               CASE WHEN i = n THEN 1.0 ELSE coalesce(d / nullif(max(d) OVER (PARTITION BY id), 0), 0)
               END AS frac,
               max(d) OVER (PARTITION BY id) AS length
        FROM (
          SELECT *, coalesce(sum(step) OVER (PARTITION BY id ORDER BY i), 0) AS d FROM (
            SELECT *, metres(lag(x) OVER w, lag(y) OVER w, x, y) AS step
            FROM (
              SELECT id, i, n, ST_X(ST_PointN(geometry, i::INT)) AS x, ST_Y(ST_PointN(geometry, i::INT)) AS y
              FROM (SELECT id, geometry, ST_NPoints(geometry) AS n,
                           unnest(range(1, ST_NPoints(geometry)::BIGINT + 1)) AS i
                    FROM {table}
                    WHERE ST_GeometryType(geometry)::VARCHAR = 'LINESTRING' AND {where}))
            WINDOW w AS (PARTITION BY id ORDER BY i))))"""


def _make_connectors(con, rank: int, label: str, earlier: list[int]) -> dict[str, int]:
    """Give src_<rank> connectors at its ends and where its segments share a vertex.

    Where one lands on a connector of an earlier source, that connector's id is used, so the two
    sources join. Lines that cross without a shared vertex are not joined: one may be a bridge.
    """
    con.execute(_METRES)
    con.execute(f"CREATE TEMP TABLE v_{rank} AS SELECT * FROM {_vertices(f'src_{rank}')}")
    con.execute(
        f"""CREATE TEMP TABLE made_{rank} AS
            SELECT id, i, frac, kx, ky FROM v_{rank}
            WHERE i = 1 OR i = n OR (kx, ky) IN (
              SELECT (kx, ky) FROM v_{rank} GROUP BY ALL HAVING count(DISTINCT id) > 1)"""
    )
    con.execute(
        f"CREATE TEMP TABLE found_{rank} (kx DOUBLE, ky DOUBLE, connector_id VARCHAR, rank INT)"
    )
    touching = 0
    keys = f"SELECT DISTINCT kx, ky FROM made_{rank}"
    for e in earlier:
        # Only the segments of the earlier source that touch one of the new points.
        near = f"""id IN (SELECT id FROM (
                     SELECT id, unnest(ST_Dump(ST_Points(geometry))).geom AS p FROM src_{e})
                   WHERE (round(ST_X(p), 7), round(ST_Y(p), 7)) IN (SELECT (kx, ky) FROM ({keys})))"""
        con.execute(
            f"CREATE OR REPLACE TEMP TABLE near AS SELECT * FROM {_vertices(f'src_{e}', near)}"
        )
        con.execute(
            f"""INSERT INTO found_{rank}
                SELECT DISTINCT v.kx, v.ky, c.connector_id, {e} FROM near v
                JOIN (SELECT id, unnest(connectors, recursive := true) FROM src_{e}) c USING (id)
                WHERE abs(c."at" - v.frac) * v.length <= 1
                  AND (v.kx, v.ky) IN (SELECT (kx, ky) FROM ({keys}))"""
        )
        touching += con.execute(
            f"""SELECT count(*) FROM (SELECT DISTINCT kx, ky FROM near
                WHERE (kx, ky) IN (SELECT (kx, ky) FROM ({keys}))
                AND (kx, ky) NOT IN (SELECT (kx, ky) FROM found_{rank}))"""
        ).fetchone()[0]
    con.execute(
        f"""CREATE OR REPLACE TABLE src_{rank} AS
            SELECT s.* REPLACE (c.connectors::{columns()["connectors"]} AS connectors)
            FROM src_{rank} s LEFT JOIN (
              SELECT id, list({{'connector_id': coalesce(f.connector_id,
                                  {quote(label)} || printf('@%.7f,%.7f', m.kx, m.ky)),
                                'at': m.frac}} ORDER BY m.i) AS connectors
              FROM made_{rank} m LEFT JOIN (
                SELECT kx, ky, arg_max(connector_id, rank) AS connector_id FROM found_{rank}
                GROUP BY ALL) f USING (kx, ky)
              GROUP BY id) c USING (id)"""
    )
    made, shared = con.execute(
        f"""SELECT count(DISTINCT (kx, ky)),
                   count(DISTINCT (kx, ky)) FILTER ((kx, ky) IN (SELECT (kx, ky) FROM found_{rank}))
            FROM made_{rank}"""
    ).fetchone()
    for table in (f"v_{rank}", f"made_{rank}", f"found_{rank}", "near"):
        con.execute(f"DROP TABLE IF EXISTS {table}")
    return {
        f"connectors made for {label}": made,
        "  joined to an earlier source's connector": shared,
        "  touching an earlier source's road between its connectors": touching,
    }


def _load_source(con, rank: int, src: dict, base: Path, earlier: list[int] = ()) -> list[str]:
    """Create src_<rank> with every column we use. Returns the problems found."""
    label = src["name"]
    make = src.get("make_connectors", False)
    if not isinstance(make, bool):
        return [f"{label}: make_connectors is true or false"]
    try:
        rel, present = _read(con, src, base, ("geometry", *USED))
    except duckdb.Error as exc:
        return [f"{label}: cannot read source: {exc}"]
    needed = ("id", "geometry", *(c for c in REQUIRED if not (make and c == "connectors")))
    missing = [c for c in needed if c not in present]
    if missing:
        return [f"{label}: missing required column(s): {', '.join(missing)}"]
    if present["geometry"].startswith("GEOMETRY"):
        geometry = "geometry::GEOMETRY"
    elif present["geometry"] == "BLOB":  # GeoParquet written without its metadata
        geometry = "ST_GeomFromWKB(geometry)"
    else:
        return [f"{label}: geometry is {present['geometry']}, expected GEOMETRY or WKB"]

    select = ", ".join(
        f'"{c}"::{t} AS "{c}"' if c in present else f'NULL::{t} AS "{c}"'
        for c, t in columns().items()
        if c != "subtype"
    )
    subtype = "coalesce(subtype::VARCHAR, 'road')" if "subtype" in present else "'road'"
    try:
        con.execute(
            f"CREATE TABLE src_{rank} AS SELECT {select}, {geometry} AS geometry, "
            f"{subtype} AS subtype, "
            f"{quote(label)} AS source, {rank} AS rank FROM {rel}"
        )
    except duckdb.Error as exc:
        return [f"{label}: a column does not match the Overture type: {exc}"]
    if make:
        src["made"] = _make_connectors(con, rank, label, list(earlier))

    counts = ", ".join(f"count(*) FILTER ({check})" for check in CHECKS.values())
    dups, *bad = con.execute(
        f"SELECT count(id) - count(DISTINCT id), {counts} FROM src_{rank}"
    ).fetchone()
    errors = [f"{label}: {n} {what}" for n, what in zip(bad, CHECKS) if n]
    if dups:
        errors.append(f"{label}: {dups} duplicate id(s)")
    used = [c for c in USED if c in present and c not in IN_SQL]
    return errors + _invalid(con, f"src_{rank}", label, used)


def _load_overlay(con, rank: int, src: dict, base: Path) -> list[str]:
    """Create src_<rank> with ids and the columns to change. Returns the problems found."""
    label = src["name"]
    try:
        rel, present = _read(con, src, base, USED)
        if fixed := [c for c in FIXED if c in present]:
            return [f"{label}: an overlay cannot change {', '.join(fixed)}"]
        changes = [c for c in USED if c in present and c != "id"]
        if "id" not in present or not changes:
            return [f"{label}: an overlay needs an id and at least one column that we read"]
        select = ", ".join(f'"{c}"::{columns()[c]} AS "{c}"' for c in ("id", *changes))
        con.execute(f"CREATE TEMP TABLE src_{rank} AS SELECT {select} FROM {rel}")
    except duckdb.Error as exc:
        return [f"{label}: cannot read source: {exc}"]
    total, ids, different = con.execute(
        f"SELECT count(*), count(nullif(id, '')), count(DISTINCT nullif(id, '')) FROM src_{rank}"
    ).fetchone()
    errors = [f"{label}: {total - ids} row(s) without an id"] if total > ids else []
    if ids > different:
        errors.append(f"{label}: {ids - different} duplicate id(s)")
    return errors + _invalid(con, f"src_{rank}", label, changes)


def _overlay(con, sources: list[dict]) -> dict[str, int]:
    """Count changes in source order, then write all overlays in a single pass."""
    counts = {}
    joins = ""
    values = {}
    for i in _ranks(sources, "overlay"):
        name = sources[i]["name"]
        different = []
        for column, *_ in con.execute(f"DESCRIBE src_{i}").fetchall():
            if column == "id":
                continue
            given = f'src_{i}."{column}"'
            before = values.get(column, f's."{column}"')
            values[column] = f"coalesce({given}, {before})"
            # Clearing an absent list leaves it empty.
            if columns()[column].endswith("[]"):
                before = f"coalesce({before}, [])"
            different.append(f"({given} IS NOT NULL AND {given} IS DISTINCT FROM {before})")

        # segments already holds the last whole row for each id. Earlier overlays apply
        # only if that row predates them. Join them here to compare against the current value.
        total, found, matched, changed = con.execute(
            f"""SELECT count(*), count(s.id), count(*) FILTER (s.rank < {i}),
                       count(*) FILTER (s.rank < {i} AND ({" OR ".join(different)}))
                FROM src_{i} LEFT JOIN segments s ON s.id = src_{i}.id{joins}"""
        ).fetchone()
        counts[f"matched by {name}"] = matched
        counts[f"changed by {name}"] = changed
        counts[f"unchanged by {name}"] = matched - changed
        counts[f"ids in {name} without a segment"] = total - found
        counts[f"ids in {name} with a later segment"] = found - matched
        joins += f" LEFT JOIN src_{i} ON src_{i}.id = s.id AND s.rank < {i}"

    replace = ", ".join(f'{value} AS "{c}"' for c, value in values.items())
    if replace:
        con.execute(
            f"CREATE TABLE changed AS SELECT s.* REPLACE ({replace}) FROM segments s{joins}"
        )
        con.execute("DROP TABLE segments")
        con.execute("ALTER TABLE changed RENAME TO segments")
    return counts


def _node_ids(con) -> None:
    """Define node_of(connector_id), a node id for each connector without numbering them all.

    Two connectors may hash the same. If any do, hash again with another seed.
    """
    for seed in range(100):
        # The hash's low bits are its weakest, so drop those. Another seed hashes another string.
        key = "c" if seed == 0 else f"c || '#{seed}'"
        con.execute(f"""CREATE OR REPLACE MACRO node_of(c) AS
                        (hash({key}) >> 2) % {CONNECTOR_NODES} + 1""")
        same = con.execute(
            """SELECT count(*) FROM (
                 SELECT node_of(c.connector_id) FROM (SELECT unnest(connectors) AS c FROM segments)
                 GROUP BY 1 HAVING min(c.connector_id) <> max(c.connector_id))"""
        ).fetchone()[0]
        if not same:
            return
    raise RuntimeError("connectors keep hashing to the same node id")


def _export(con, work: Path, found: set[str]) -> int:
    """Write segments to parquet files of PART rows each, with node ids for their connectors, and
    those `found` to be roundabouts marked.

    Returns the number of files.
    """
    con.execute("CREATE TABLE roundabouts AS SELECT unnest(?::VARCHAR[]) AS id", [sorted(found)])
    _node_ids(con)
    # Turn restrictions and signs need to find the ways of the segments they mention.
    con.execute(
        """CREATE TABLE referenced AS
           SELECT id FROM segments WHERE prohibited_transitions IS NOT NULL
           UNION SELECT unnest(flatten(list_transform(prohibited_transitions,
                        lambda p: list_transform(p.sequence, lambda s: s.segment_id)))) FROM segments
           UNION SELECT unnest(destinations).to_segment_id FROM segments"""
    )
    # Deduplicate matched points only. Repeated vertices must not duplicate a control,
    # but keeping every unmatched vertex in a global hash table wastes memory.
    con.execute(
        """CREATE TABLE placed AS
           SELECT id, list({'kind': kind, 'x': x, 'y': y, 'tags': tags, 'name': name}
                           ORDER BY kind, x, y) AS points
           FROM (SELECT DISTINCT id, kind, x, y, tags, name
                 FROM (SELECT id, round(ST_X(p.geom), 7) AS x, round(ST_Y(p.geom), 7) AS y
                       FROM (SELECT id, unnest(ST_Dump(ST_Points(geometry))) AS p FROM segments))
                 JOIN points USING (x, y))
           GROUP BY id"""
    )
    # Each part owns a contiguous range of source rows and IDs even when deleting
    # rail rows leaves a gap. Preserve that range when writing the worker inputs.
    occupied = {
        part for (part,) in con.execute(f"SELECT DISTINCT rowid // {PART} FROM segments").fetchall()
    }
    parts = max(occupied, default=-1) + 1
    query = f"""
              SELECT s.* EXCLUDE (geometry), ST_AsWKB(ST_Force2D(geometry))::BLOB AS wkb,
                     list_transform(connectors, lambda c: node_of(c.connector_id)) AS nodes, points,
                     s.id IN (SELECT id FROM referenced WHERE id IS NOT NULL) AS referenced,
                     s.id IN (SELECT id FROM roundabouts) AS roundabout,
                     s.id IN (SELECT id FROM short_tons) AS short_tons, {_TILE} AS tile,
                     s.rowid // {PART} AS part
              FROM segments s LEFT JOIN placed USING (id)"""
    # Partition in one pass. Flush around a row group instead of buffering many
    # entire parts per thread. DuckDB may rotate files or omit a rail-only part.
    con.execute("SET partitioned_write_flush_threshold = 10000")
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        con.execute(
            f"""COPY ({query}) TO {quote(tmp)} (FORMAT parquet, COMPRESSION zstd,
                ROW_GROUP_SIZE 10000, PARTITION_BY (part), WRITE_PARTITION_COLUMNS true)"""
        )
        for part in range(parts):
            paths = sorted((Path(tmp) / f"part={part}").glob("*.parquet"))
            if bool(paths) != (part in occupied):
                raise SchemaError(f"unexpected output for prepared part {part}")
            target = work / checkpoint.shard(part)
            if len(paths) == 1:
                paths[0].replace(target)
            else:
                source = (
                    "FROM read_parquet(?, hive_partitioning=false)" if paths else query + " LIMIT 0"
                )
                con.execute(
                    f"""COPY ({source}) TO {quote(target)}
                        (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 10000)""",
                    [[literal(path) for path in paths]] if paths else [],
                )
    return parts


# Valhalla's tile at its local level (0.25 degrees) where a segment begins, numbered as Valhalla does:
# by row from the south, then by column from the west.
_TILE = """coalesce(floor((ST_Y(ST_StartPoint(geometry)) + 90) / 0.25)::BIGINT * 1440
                     + floor((ST_X(ST_StartPoint(geometry)) + 180) / 0.25)::BIGINT, 0)"""


def _rows(path: Path, part: int) -> Iterator[dict]:
    with duckdb.connect(config={"threads": 1}) as con:
        con.execute("SET enable_progress_bar = false")
        cur = con.execute(
            f"""SELECT * EXCLUDE (part) FROM read_parquet({quote(literal(path))}, hive_partitioning=false) WHERE part = {part}
                ORDER BY tile, rank, id"""
        )
        keys = [d[0] for d in cur.description]
        while batch := cur.fetchmany(BATCH):
            for row in batch:
                yield dict(zip(keys, row))


def _flatten_part(
    part: int, parts: int, work: Path, out: Path, options: Options, *, rust=None
) -> Batch:
    """Each part has its own range of way and node ids, so parts do not have to wait."""
    first_way = part * (MAX_WAY_ID // parts) + 1
    first_node = CONNECTOR_NODES + part * 2**40 + 1
    source = work / checkpoint.shard(part)
    if rust:
        batch = rust(source, out, part, first_way, first_node, options)
    else:
        batch = flatten(_rows(source, part), out, part, first_way, first_node, options)
        checkpoint.write_rules(source, out / f"rules.{part:04}.parquet")
    if batch.counts["ways"] > MAX_WAY_ID // parts or first_way + batch.counts["ways"] > MAX_WAY_ID:
        raise SchemaError(f"part {part} ran out of way IDs")
    return batch


def _select_worker(worker: str) -> Rust | None:
    if worker == "python":
        return None
    if worker != "rust":
        raise SchemaError(f"unknown worker {worker!r}, choose python or rust")
    try:
        return Rust.installed()
    except (ImportError, OSError, ValueError) as exc:
        raise SchemaError(
            f"install ov-worker {VERSION} for --worker rust (see docs/worker-wheels.md): {exc}"
        ) from exc


def _ranks(sources: list[dict], kind: str) -> list[int]:
    return [i for i, s in enumerate(sources) if s.get("type", "segment") == kind]


@contextmanager
def _staging(out: Path, scratch: Path | None, *, fresh=False):
    """Keep results on the output filesystem and let DuckDB spill to separate local storage."""
    out.parent.mkdir(parents=True, exist_ok=True)
    if scratch is not None:
        scratch.mkdir(parents=True, exist_ok=True)
    replacing = not fresh and out.is_dir()
    parent = out if replacing else out.parent
    with (
        tempfile.TemporaryDirectory(prefix=".overture-", dir=parent) as stage,
        tempfile.TemporaryDirectory(prefix=".overture-", dir=scratch or parent) as tmp,
    ):
        result, work = Path(stage) / "result", Path(tmp)
        with duckdb.connect(work / "work.duckdb") as con:
            yield con, work, result
        if replacing:
            _publish(result, out)
        else:
            # A concurrent writer may have populated this target since conversion began.
            result.rename(out)


def build(
    config_path: Path,
    out: Path,
    *,
    save: Path | None = None,
    scratch: Path | None = None,
    prepare_only: bool = False,
    export_map: bool = True,
    worker: str = "python",
) -> dict:
    """Validate sources and write tile builder input to `out`. Returns a summary."""
    config = tomllib.loads(config_path.read_text())
    sources = config.get("source", [])
    if not sources or any(
        not isinstance(s.get("name"), str) or not s["name"].strip() for s in sources
    ):
        raise SchemaError("need at least one [[source]], each with a name")
    if bad := {str(s.get("type", "segment")) for s in sources} - set(TYPES):
        raise SchemaError(f"unknown source type(s): {sorted(bad)}; choose from {', '.join(TYPES)}")
    if not _ranks(sources, "segment"):
        raise SchemaError("need at least one [[source]] of type 'segment'")
    # No default: a wrong guess gives plausible but wrong turn costs and directions.
    side = config.get("driving_side")
    if side not in ("right", "left"):
        raise SchemaError('set driving_side = "right" or "left"')
    options = Options(
        side == "right",
        bool(config.get("cars_on_ferries", False)),
        bool(config.get("alternate_names", False)),
        bool(config.get("infer_roundabouts", True)),
    )

    if prepare_only and (
        save is not None
        or out.exists()
        or (scratch and scratch.resolve().is_relative_to(out.resolve()))
    ):
        raise SchemaError("prepare needs a new output directory separate from scratch")
    if save is not None and (
        save.exists()
        or save.resolve().is_relative_to(out.resolve())
        or out.resolve().is_relative_to(save.resolve())
    ):
        raise SchemaError("choose a new checkpoint directory separate from the output")
    if scratch and save and scratch.resolve().is_relative_to(save.resolve()):
        raise SchemaError("choose scratch space outside the checkpoint")
    with _staging(out, scratch, fresh=prepare_only) as (con, work, staged):
        return _build(
            config,
            sources,
            config_path,
            options,
            work,
            staged,
            con,
            staged if prepare_only else save,
            export_map,
            _select_worker(worker),
        )


def _publish(staged: Path, out: Path):
    """Only replace a previous transform once conversion succeeds. Install its manifest last."""
    previous = out / "manifest.json"
    owned = {}
    if previous.exists():
        try:
            data = json.loads(previous.read_text())
            if data["format"] not in (1, 2, records.FORMAT) or not isinstance(data["files"], dict):
                raise ValueError
            owned = data["files"]
        except (ValueError, KeyError, TypeError) as exc:
            raise SchemaError(f"unrecognized manifest in {out}, choose a new output") from exc

    # Check every conflict before touching the old build. Never use a manifest key as a path.
    old = []
    for path in out.iterdir():
        table, _, suffix = path.name.partition(".")
        native = table in records.LOCAL + records.GLOBAL and "." in suffix
        if not (
            native
            and path.suffix in (".tsv", ".parquet")
            or path.name in ("admins.tsv", "admins.parquet", "way_map.parquet", "skipped.parquet")
        ):
            continue
        if (
            native
            and not suffix.rsplit(".", 1)[0].isdigit()
            or path.name not in owned
            or not path.is_file()
            or path.is_symlink()
            or manifest.digest(path) != owned[path.name]
        ):
            raise SchemaError(f"unmanaged or modified file {path}, choose a new output")
        old.append(path)
    previous.unlink(missing_ok=True)
    for path in old:
        path.unlink()
    for path in staged.iterdir():
        if path.name != "manifest.json":
            path.replace(out / path.name)
    (staged / "manifest.json").replace(out / "manifest.json")


def _build(
    config,
    sources,
    config_path: Path,
    options: Options,
    work: Path,
    out: Path,
    con,
    save: Path | None,
    export_map: bool,
    rust: Rust | None,
) -> dict:
    base = config_path.parent
    lap = Laps()
    con.execute("INSTALL spatial; LOAD spatial; INSTALL httpfs; LOAD httpfs;")
    con.execute("SET s3_region = 'us-west-2'; SET enable_progress_bar = false")
    for statement in config.get("setup", []):  # e.g. attach a Postgres database
        con.execute(statement)

    errors = []
    for rank, src in enumerate(sources):
        if src.get("type") in ("division_area", "division"):
            errors += _load_divisions(con, rank, src, base)
        elif src.get("type") in ("infrastructure", "overlay"):
            load = _load_points if src["type"] == "infrastructure" else _load_overlay
            errors += load(con, rank, src, base)
        else:
            errors += _load_source(con, rank, src, base, _ranks(sources[:rank], "segment"))
    if errors:
        raise SchemaError("input does not match the Overture schema:\n  - " + "\n  - ".join(errors))
    lap("read and check the sources")

    ranks = _ranks(sources, "segment")
    union = " UNION ALL ".join(f"SELECT * FROM src_{i}" for i in ranks)
    # A segment from a later source replaces one with the same id. Releases come in spatial order,
    # which the export keeps, so this keeps the order of each source (a window function would not).
    newest = " UNION ALL ".join(
        f"SELECT * FROM src_{i}" + "".join(f" ANTI JOIN src_{j} USING (id)" for j in ranks if j > i)
        for i in ranks
    )
    # Preserve source priority and class order. Within a tie prefer an explicit access tag.
    # A point ID may be absent or repeated, so finish with the actual contents in key order.
    all_points = "".join(
        f" UNION ALL SELECT *, {i} FROM src_{i}" for i in _ranks(sources, "infrastructure")
    )
    con.execute(
        f"""CREATE TABLE points AS
            WITH candidates AS (
              SELECT kind, round(x, 7) AS x, round(y, 7) AS y, tags, name, point_id, rank
              FROM (
                SELECT NULL::VARCHAR AS kind, NULL::DOUBLE AS x, NULL::DOUBLE AS y,
                       NULL::MAP(VARCHAR, VARCHAR) AS tags, NULL::VARCHAR AS name,
                       NULL::VARCHAR AS point_id, -1 AS rank
                {all_points}) WHERE kind IS NOT NULL)
            SELECT kind, x, y, tags, name,
                   count(*) OVER tied AS n,
                   min(tags['access']) OVER tied <> max(tags['access']) OVER tied AS conflict,
                   count(DISTINCT (list_sort(map_entries(tags)), name)) OVER tied AS variants
            FROM candidates
            WINDOW tied AS (PARTITION BY x, y, rank, kind)
            QUALIFY row_number() OVER (PARTITION BY x, y ORDER BY rank DESC, kind,
                tags['access'] IS NULL, point_id NULLS LAST, list_sort(map_entries(tags)), name) = 1"""
    )
    ties, conflicts, identical = con.execute(
        """SELECT count(*), count(*) FILTER (conflict), count(*) FILTER (variants = 1)
           FROM points WHERE n > 1"""
    ).fetchone()
    total = con.execute(f"SELECT count(*) FROM ({union})").fetchone()[0]
    if len(ranks) == 1:  # nothing to replace, so no need to copy
        con.execute(f"ALTER TABLE src_{ranks[0]} RENAME TO segments")
    else:
        con.execute(f"CREATE TABLE segments AS {newest}")
    kept = con.execute("SELECT count(*) FROM segments").fetchone()[0]
    changed = _overlay(con, sources)
    lap("combine the sources")
    out.mkdir()
    areas = admins.export(con, out, _ranks(sources, "division_area"), _ranks(sources, "division"),
                          options.drive_on_right)  # fmt: skip
    lap("countries and states")
    for i in range(len(sources)):
        con.execute(f"DROP TABLE IF EXISTS src_{i}")
    con.execute(
        "CREATE TABLE rail AS SELECT id, source, 'rail segment' FROM segments WHERE subtype = 'rail'"
    )
    con.execute("DELETE FROM segments WHERE subtype = 'rail'")
    found = roundabouts.find(con, options.drive_on_right) if options.roundabouts else set()
    lap("find roundabouts")
    if save and save != out:
        save.mkdir(parents=True)
    parts = _export(con, save or work, found)
    lap("give connectors node ids and place points")

    made = {k: v for s in sources for k, v in s.get("made", {}).items()}
    stats = {
        "replaced": total - kept,
        "locations with tied infrastructure points": ties,
        "tied locations with conflicting access tags": conflicts,
        "tied locations with identical tags and name": identical,
        **made,
        **changed,
        "segments found to be roundabouts": len(found),
        "countries and states": areas,
    }
    plan = {
        "parts": parts,
        "stats": stats,
        "origin": manifest.provenance(config_path, sources, options),
    }
    # Keep the collision-checked connector IDs when resolving turns on another host.
    con.execute(
        """CREATE TEMP TABLE turn_nodes AS
           WITH rules AS (SELECT unnest(prohibited_transitions) AS rule FROM segments),
                steps AS (SELECT unnest(rule.sequence).connector_id AS id FROM rules)
           SELECT DISTINCT id, node_of(id) AS node FROM steps"""
    )
    if save is not None:
        checkpoint.save(save, con, out / "admins.parquet", plan)
        lap("save checkpoint")
        if save == out:
            return {"parts": parts, "seconds": lap.seconds}
    for table in ("segments", "placed", "points", "referenced", "roundabouts", "short_tons"):
        con.execute(f"DROP TABLE {table}")
    return _finish(con, save or work, out, plan, lap, export_map=export_map, rust=rust)


def _convert(folder, plan, cache, part, *, rust=None):
    target = cache / f"{part:04}"
    if target.exists():
        checkpoint.read_part(target, plan, part)
        return
    source = checkpoint.shard(part)
    checkpoint.verify(folder, plan, source)
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".part-{part}-", dir=cache) as tmp:
        staged = Path(tmp) / "part"
        staged.mkdir()
        batch = _flatten_part(
            part, plan["parts"], folder, staged, Options(**plan["origin"]["options"]), rust=rust
        )
        if rust:
            with duckdb.connect(config={"threads": 1}) as con:
                checkpoint.check_tables(con, staged, [batch], first=part, parts=plan["parts"])
            checkpoint.save_part(staged, plan, part, batch, producer=rust.producer)
            checkpoint.part_metadata(staged, plan, part)
        else:
            checkpoint.save_part(staged, plan, part, batch)
        # Two attempts can finish simultaneously. Keep the first complete result.
        try:
            staged.rename(target)
        except OSError:
            if not target.is_dir():
                raise
            checkpoint.read_part(target, plan, part)


def _overlap(a, b):
    a, b = a.resolve(), b.resolve()
    return a.is_relative_to(b) or b.is_relative_to(a)


def convert_part(
    folder: Path, part: int, cache: Path, *, plan_id: str | None = None, worker: str = "python"
) -> dict:
    """Run one worker with only the plan, marker and selected input file available."""
    if _overlap(cache, folder):
        raise SchemaError("choose a parts directory separate from the checkpoint")
    try:
        plan = checkpoint.read(folder, plan_id)
        if type(part) is not int or not 0 <= part < plan["parts"]:
            raise ValueError(f"part {part} outside plan of {plan['parts']} parts")
        _convert(folder, plan, cache, part, rust=_select_worker(worker))
        return checkpoint.part_metadata(cache / f"{part:04}", plan, part)
    except (ValueError, KeyError, OSError, TypeError, duckdb.Error) as exc:
        raise SchemaError(f"cannot convert part {part}: {exc}") from exc


def resume(
    folder: Path,
    out: Path,
    *,
    scratch: Path | None = None,
    cache: Path | None = None,
    export_map: bool = True,
    worker: str = "python",
) -> dict:
    """Resume locally, converting any parts missing from the cache."""
    rust = _select_worker(worker)
    stage = partial(_reuse, folder, cache, rust=rust) if cache else None
    return _restore(
        folder, out, scratch=scratch, cache=cache, export_map=export_map, stage=stage, rust=rust
    )


def _load_turn_nodes(con, folder):
    con.execute(
        "CREATE TEMP TABLE turn_nodes AS FROM read_parquet(?, hive_partitioning=false)",
        [literal(folder / "nodes.parquet")],
    )


def resolve_parts(folder: Path, out: Path, plan: dict, ready: dict) -> dict:
    """Resolve only the linking tables. No worker road geometry is required."""
    with duckdb.connect(
        folder / "resolve.duckdb", config={"threads": 1, "memory_limit": "256MB"}
    ) as con:
        _load_turn_nodes(con, folder)
        checkpoint.check_schemas(con, out, records.LINKS, range(plan["parts"]))
        connect(con, plan["parts"], out)
    return checkpoint.save_resolution(out, plan, ready)


def _restore(
    folder, out, *, scratch, export_map, stage, cache=None, plan_id=None, resolved=False, rust=None
):
    """Restore global tables and give the selected part source private output staging."""
    lap = Laps()
    if out.exists() or out.resolve().is_relative_to(folder.resolve()):
        raise SchemaError("resume needs a new output directory outside the checkpoint")
    if cache and (_overlap(cache, folder) or _overlap(cache, out)):
        raise SchemaError("choose a parts directory separate from the checkpoint and output")
    if scratch and any(
        scratch.resolve().is_relative_to(p.resolve()) for p in (folder, out, cache) if p
    ):
        raise SchemaError("choose scratch space outside checkpoint, parts and output")
    try:
        plan = checkpoint.read(folder, plan_id)
        for name in plan["files"]:
            if resolved and name == "nodes.parquet":
                continue
            if stage is None or not name.startswith("segments."):
                checkpoint.verify(folder, plan, name)
        with _staging(out, scratch, fresh=True) as (con, _, staged):
            staged.mkdir()
            # Resume runs without the original setup SQL. Let the coordinator spill
            # larger joins and sorts into its private scratch directory.
            con.execute("SET memory_limit = '256MB'")
            con.execute("SET threads = 1")
            if "admins.parquet" in plan["files"]:
                shutil.copyfile(folder / "admins.parquet", staged / "admins.parquet")
            con.execute(
                "CREATE TABLE rail AS FROM read_parquet(?, hive_partitioning=false)",
                [literal(folder / "rail.parquet")],
            )
            if not resolved:
                _load_turn_nodes(con, folder)
            lap("load checkpoint")
            return _finish(
                con,
                folder,
                staged,
                plan,
                lap,
                stage=stage,
                export_map=export_map,
                resolved=resolved,
                rust=rust,
            )
    except (ValueError, KeyError, TypeError, FileNotFoundError, duckdb.Error) as exc:
        raise SchemaError(f"cannot resume {folder}: {exc}") from exc


def _run(job, pending):
    if len(pending) <= 1:
        return [job(i) for i in pending]
    # DuckDB has threads running, which a forked process would inherit in a broken state.
    with ProcessPoolExecutor(min(len(pending), cores()), mp_context=get_context("spawn")) as pool:
        return list(pool.map(job, pending))


def _reuse(folder, cache, plan, out, *, rust=None):
    # Reject a mixed or damaged cache before adding new results.
    ready = {}
    for i in range(plan["parts"]):
        result = cache / f"{i:04}"
        if result.exists():
            ready[i] = checkpoint.read_part(result, plan, i, out)
    pending = [i for i in range(plan["parts"]) if i not in ready]
    _run(partial(_convert, folder, plan, cache, rust=rust), pending)
    for i in pending:
        ready[i] = checkpoint.read_part(cache / f"{i:04}", plan, i, out)
    return ready


def _finish(con, work, out, plan, lap, *, export_map, stage=None, resolved=False, rust=None):
    # The tile header is uint64. Keep the ID exactly representable in JSON clients.
    build_id = (1 << 52) | secrets.randbits(52)
    parts, stats, origin = plan["parts"], plan["stats"], plan["origin"]
    verified = {}
    workers = []
    if stage is not None:
        ready = stage(plan, out)
        lap("stage verified parts")
        batches = []
        # Completion order must not affect the signs or pieces of a restriction.
        for i in range(parts):
            meta = ready.pop(i)
            if meta["producer"] not in workers:
                workers.append(meta["producer"])
            batches.append(Batch(meta["counts"], Counter(meta["sources"])))
            # Only local tables pass through staging unchanged. Reports are rewritten.
            for table in records.LOCAL:
                name = f"{table}.{i:04}.parquet"
                verified[name] = meta["files"][name]
        checkpoint.check_tables(con, out, batches, resolved=resolved)
    else:
        job = partial(
            _flatten_part,
            rust=rust,
            parts=parts,
            work=work,
            out=out,
            options=Options(**origin["options"]),
        )
        try:
            batches = _run(job, range(parts))
            if rust:
                checkpoint.check_tables(con, out, batches)
        except (ValueError, duckdb.Error) as exc:
            if not rust:
                raise
            raise SchemaError(f"Rust conversion failed: {exc}") from exc
        if parts:
            workers.append(rust.producer if rust else manifest.producer(origin))
    counts = {k: sum(b.counts[k] for b in batches) for k in batches[0].counts} if batches else {}
    # After source replacement each segment belongs to exactly one batch.
    totals = Counter()
    for batch in batches:
        totals.update(batch.sources)
    rows = sorted(totals.items())
    lap("make ways and nodes")
    con.execute("SET threads = 1")
    if resolved:
        for table, key in (("restrictions", "turn restrictions"), ("signs", "signs")):
            counts[key] = con.execute(
                "SELECT count(*) FROM read_parquet(?, hive_partitioning=false)",
                [literal(out / f"{table}.{parts:04}.parquet")],
            ).fetchone()[0]
    else:
        counts |= connect(con, parts, out)
    lap("turn restrictions and signs")

    # Internal files carry their own keys. Never infer columns from e.g. a part=1 folder.
    # Read the planned parts only. The resolver contributes one additional skip file.
    # Workers emit increasing way IDs in disjoint ranges. Stream their files in
    # numeric part order, even if a source setup disabled insertion order.
    con.execute("SET preserve_insertion_order = true")

    def report(name, query, paths):
        con.execute(
            f"""COPY ({query}) TO {quote(out / f"{name}.parquet")}
                (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {records.GROUP},
                 KV_METADATA {{ov_build_id: '{build_id}'}})""",
            [[literal(path) for path in paths]] if paths else [],
        )

    source = "FROM read_parquet(?, hive_partitioning=false)"
    if export_map:
        ways = [out / f"ways.{i:04}.parquet" for i in range(parts)]
        if ways:
            report("way_map", f"SELECT {records.MAPPING} {source}", ways)
        else:
            con.execute(f"CREATE TEMP TABLE empty_way_map ({records.SCHEMAS['way_map']})")
            report("way_map", "FROM empty_way_map", [])
    paths = [out / f"skipped.{i:04}.parquet" for i in range(parts + 1)]
    report("skipped", source + " UNION ALL FROM rail", paths)
    for path in paths:
        path.unlink()
    skipped = con.execute(
        f"""SELECT reason, count(DISTINCT segment_id) FROM read_parquet({quote(literal(out / "skipped.parquet"))}, hive_partitioning=false)
            GROUP BY ALL ORDER BY 2 DESC, 1"""
    ).fetchall()
    lap("way map and report")
    stats.update(counts)
    coverage = {
        "segments_by_source": dict(rows),
        "skipped_by_reason": dict(skipped),
        "counts": stats,
    }
    manifest.write(out, build_id, origin, coverage, verified, workers)
    lap("build manifest")
    return {"rows": rows, "skipped": skipped, **stats, "seconds": lap.seconds}
