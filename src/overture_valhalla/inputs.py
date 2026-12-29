"""Read, validate and combine configured segment, overlay, point and division sources."""

from __future__ import annotations

from pathlib import Path

import duckdb

from . import admins
from .schema import POINT_CLASSES, REQUIRED, ROAD_CLASSES, USED, columns, problem
from .sql import literal, quote

BATCH = 5_000
TYPES = ("segment", "overlay", "infrastructure", "division_area", "division")
FIXED = ("geometry", "connectors", "subtype")  # what an overlay cannot change
# Checked in SQL, the first two because nearly every row has its own value.
IN_SQL = ("id", "connectors", "subtype")


class SchemaError(ValueError):
    """Input does not follow the parts of the Overture schema we rely on."""


def ranks(sources: list[dict], kind: str) -> list[int]:
    return [i for i, s in enumerate(sources) if s.get("type", "segment") == kind]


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
    f"coalesce(class, '') NOT IN ({', '.join(map(quote, ROAD_CLASSES))})",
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
                FROM {rel} WHERE class IN ({", ".join(map(quote, POINT_CLASSES))})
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


# Keep distance calculations in sync with worker/src/geometry.rs.
WGS84_A, WGS84_E2 = 6378137.0, 0.00669437999014
_METRES = f"""CREATE OR REPLACE TEMP MACRO wgs84_w(lat0, lat1) AS
                1 - {WGS84_E2} * sin(radians((lat0 + lat1) / 2)) ** 2;
              CREATE OR REPLACE TEMP MACRO metres(lon0, lat0, lon1, lat1) AS
                sqrt((radians(lon1 - lon0) * cos(radians((lat0 + lat1) / 2))) ** 2
                     + (radians(lat1 - lat0) * {1 - WGS84_E2} / wgs84_w(lat0, lat1)) ** 2)
                * {WGS84_A} / sqrt(wgs84_w(lat0, lat1))"""


def _vertices(table: str, where: str = "true") -> str:
    """Every vertex of the segments in `table`, with the same length fraction as the worker."""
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
    for i in ranks(sources, "overlay"):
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


def read(con, sources: list[dict], base: Path) -> None:
    """Materialize the configured projections as src_<rank> tables before replacement."""
    errors = []
    for rank, src in enumerate(sources):
        if src.get("type") in ("division_area", "division"):
            errors += _load_divisions(con, rank, src, base)
        elif src.get("type") in ("infrastructure", "overlay"):
            load = _load_points if src["type"] == "infrastructure" else _load_overlay
            errors += load(con, rank, src, base)
        else:
            errors += _load_source(con, rank, src, base, ranks(sources[:rank], "segment"))
    if errors:
        raise SchemaError("input does not match the Overture schema:\n  - " + "\n  - ".join(errors))


def combine(con, sources: list[dict]) -> dict:
    """Create segments and points, retaining division sources for the admin export."""
    segments = ranks(sources, "segment")
    union = " UNION ALL ".join(f"SELECT * FROM src_{i}" for i in segments)
    # A segment from a later source replaces one with the same id. Releases come in spatial order,
    # which the export keeps, so this keeps the order of each source (a window function would not).
    newest = " UNION ALL ".join(
        f"SELECT * FROM src_{i}"
        + "".join(f" ANTI JOIN src_{j} USING (id)" for j in segments if j > i)
        for i in segments
    )
    # Preserve source priority and class order. Within a tie prefer an explicit access tag.
    # A point ID may be absent or repeated, so finish with the actual contents in key order.
    all_points = "".join(
        f" UNION ALL SELECT *, {i} FROM src_{i}" for i in ranks(sources, "infrastructure")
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
    if len(segments) == 1:  # nothing to replace, so no need to copy
        con.execute(f"ALTER TABLE src_{segments[0]} RENAME TO segments")
    else:
        con.execute(f"CREATE TABLE segments AS {newest}")
    kept = con.execute("SELECT count(*) FROM segments").fetchone()[0]
    changed = _overlay(con, sources)
    made = {k: v for s in sources for k, v in s.get("made", {}).items()}
    return {
        "replaced": total - kept,
        "locations with tied infrastructure points": ties,
        "tied locations with conflicting access tags": conflicts,
        "tied locations with identical tags and name": identical,
        **made,
        **changed,
    }
