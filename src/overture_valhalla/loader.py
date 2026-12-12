"""Validate Overture-schema sources and turn them into files Valhalla's tile builder can use."""

from __future__ import annotations

import tomllib
from collections.abc import Iterator
from pathlib import Path

import duckdb

from .graph import write_graph
from .schema import OPTIONAL, REQUIRED

BATCH = 20_000


class SchemaError(ValueError):
    """Input does not follow the parts of the Overture schema we rely on."""


def _quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _relation(src: dict, base: Path) -> str:
    if ("path" in src) == ("query" in src):
        raise SchemaError(f"source {src.get('name')!r}: give exactly one of 'path' or 'query'")
    if "query" in src:
        return f"({src['query']})"
    path = src["path"]
    if "://" not in path and not Path(path).is_absolute():
        path = str(base / path)
    return f"read_parquet({_quote(path)})"


# Each check counts bad rows. Connector checks apply to roads only.
CHECKS = {
    "row(s) without an id or geometry": "id IS NULL OR geometry IS NULL",
    "row(s) whose geometry is not LINESTRING": "ST_GeometryType(geometry)::VARCHAR <> 'LINESTRING'",
    "row(s) with coordinates outside longitude/latitude range": "ST_XMin(geometry) < -180 OR "
    "ST_XMax(geometry) > 180 OR ST_YMin(geometry) < -90 OR ST_YMax(geometry) > 90",
    "road(s) without connectors": "is_road AND coalesce(len(connectors), 0) = 0",
    "road(s) with a connector that has no id, or no `at` between 0 and 1": "is_road AND "
    "len(list_filter(connectors, lambda c: c.connector_id IS NULL "
    'OR NOT coalesce(c."at" BETWEEN 0 AND 1, false))) > 0',
}


def _load_source(con, rank: int, src: dict, base: Path) -> list[str]:
    """Create src_<rank> with every column we use. Returns the problems found."""
    label = src["name"]
    rel = _relation(src, base)
    try:
        present = {r[0]: r[1] for r in con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()}
    except duckdb.Error as exc:
        return [f"{label}: cannot read source: {exc}"]
    missing = [c for c in ("id", "geometry", *REQUIRED) if c not in present]
    if missing:
        return [f"{label}: missing required column(s): {', '.join(missing)}"]
    if present["geometry"].startswith("GEOMETRY"):
        geometry = "geometry::GEOMETRY"
    elif present["geometry"] == "BLOB":  # GeoParquet written without its metadata
        geometry = "ST_GeomFromWKB(geometry)"
    else:
        return [f"{label}: geometry is {present['geometry']}, expected GEOMETRY or WKB"]

    columns = {"id": "VARCHAR", **REQUIRED, **OPTIONAL}
    select = ", ".join(
        f'"{c}"::{t} AS "{c}"' if c in present else f'NULL::{t} AS "{c}"'
        for c, t in columns.items()
    )
    try:
        con.execute(
            f"CREATE TEMP TABLE src_{rank} AS SELECT {select}, {geometry} AS geometry, "
            f"coalesce(subtype, 'road') = 'road' AS is_road, "
            f"{_quote(label)} AS source, {rank} AS rank FROM {rel}"
        )
    except duckdb.Error as exc:
        return [f"{label}: a column does not match the Overture type: {exc}"]

    counts = ", ".join(f"count(*) FILTER ({check})" for check in CHECKS.values())
    dups, *bad = con.execute(
        f"SELECT count(id) - count(DISTINCT id), {counts} FROM src_{rank}"
    ).fetchone()
    errors = [f"{label}: {n} {what}" for n, what in zip(bad, CHECKS) if n]
    if dups:
        errors.append(f"{label}: {dups} duplicate id(s)")
    return errors


def _rows(con) -> Iterator[dict]:
    """Roads in a stable order, a batch at a time."""
    names = [*REQUIRED, *OPTIONAL]
    cols = ", ".join(f'"{c}"' for c in names if c != "names")
    cur = con.execute(
        f"""SELECT id, source, {cols}, names."primary" AS name,
                   ST_AsWKB(ST_Force2D(geometry))::BLOB AS wkb
            FROM segments ORDER BY rank, id"""
    )
    keys = [d[0] for d in cur.description]
    while batch := cur.fetchmany(BATCH):
        for row in batch:
            yield dict(zip(keys, row))


def build(config_path: Path, out: Path) -> dict:
    """Validate sources and write tile builder input to `out`. Returns a summary."""
    config = tomllib.loads(config_path.read_text())
    sources = config.get("source", [])
    if not sources or any("name" not in s for s in sources):
        raise SchemaError("need at least one [[source]], each with a name")
    if bad := {str(s.get("type", "segment")) for s in sources} - {"segment"}:
        raise SchemaError(f"unknown source type(s): {sorted(bad)}; only 'segment' is used")
    # No default: a wrong guess gives plausible but wrong turn costs and directions.
    side = config.get("driving_side")
    if side not in ("right", "left"):
        raise SchemaError('set driving_side = "right" or "left"')

    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial; INSTALL httpfs; LOAD httpfs;")
    con.execute("SET s3_region = 'us-west-2'")
    for statement in config.get("setup", []):  # e.g. attach a Postgres database
        con.execute(statement)

    errors = []
    for rank, src in enumerate(sources):
        errors += _load_source(con, rank, src, config_path.parent)
    if errors:
        raise SchemaError("input does not match the Overture schema:\n  - " + "\n  - ".join(errors))

    union = " UNION ALL ".join(f"SELECT * FROM src_{i}" for i in range(len(sources)))
    con.execute(
        f"""CREATE TABLE segments AS SELECT * FROM ({union}) WHERE true
            QUALIFY row_number() OVER (PARTITION BY id ORDER BY rank DESC) = 1"""
    )
    total = con.execute(f"SELECT count(*) FROM ({union})").fetchone()[0]
    kept = con.execute("SELECT count(*) FROM segments").fetchone()[0]
    con.execute("DELETE FROM segments WHERE NOT is_road")

    out.mkdir(parents=True, exist_ok=True)
    stats = write_graph(_rows(con), out, drive_on_right=side == "right")
    for name in ("way_map", "skipped"):
        tsv = out / f"{name}.tsv"
        con.execute(
            f"""COPY (SELECT * FROM read_csv({_quote(tsv)}, delim='\t', header=true, quote='',
                      escape='', types={{'segment_id': 'VARCHAR', 'source': 'VARCHAR'}}))
                TO {_quote(out / f"{name}.parquet")}"""
        )
        tsv.unlink()
    rows = con.execute(
        f"""SELECT source, count(DISTINCT segment_id) FROM {_quote(out / "way_map.parquet")}
            GROUP BY ALL ORDER BY ALL"""
    ).fetchall()
    skipped = con.execute(
        f"""SELECT reason, count(DISTINCT segment_id) FROM {_quote(out / "skipped.parquet")}
            GROUP BY ALL ORDER BY 2 DESC, 1"""
    ).fetchall()
    return {"rows": rows, "skipped": skipped, "replaced": total - kept, **stats}
