"""Countries and states for Valhalla, from Overture's divisions theme.

Valhalla's tile build looks up each junction in an admin database, a SpatiaLite file usually made
from OSM boundaries by `valhalla_build_admins`. It gives each road its country and state codes,
marks where a route crosses a border, and sets the side traffic keeps to. Here it is made from
`division_area` (the shapes) and `division` (the driving side, in `norms`) instead: this writes
admins.parquet, and docker/build_admins.py turns that into the database inside the tile build.
"""

from pathlib import Path

from .sql import literal

LEVELS = {"country": 2, "dependency": 2, "region": 4}  # Valhalla reads levels 2 and 4 only
# Valhalla names streets at junctions in these, as its own build does.
INTERSECTION_NAMES = ("JP", "KP", "KR", "NI")
MARGIN = 0.1  # degrees kept around the roads, so that every junction falls inside
# Valhalla takes weights on roads in these countries to be in short tons, and converts them.
SHORT_TONS = ("US", "MM", "LR")


def export(con, out: Path, areas: list[int], norms: list[int], drive_on_right: bool) -> int:
    """Write out/admins.parquet from the src_<rank> tables of the division sources. Returns its rows.

    Shapes are cut to the area around the segments. Where a division has both a land shape and
    one that takes in its waters, the second is used, as OSM's boundaries do.

    Also makes the table short_tons: the segments with a weight limit that begin in a country
    where Valhalla reads weights as short tons.
    """
    path = out / "admins.parquet"
    path.unlink(missing_ok=True)
    con.execute("CREATE OR REPLACE TABLE short_tons (id VARCHAR)")
    if not areas:
        return 0
    union = " UNION ALL ".join(f"SELECT *, {i} AS rank FROM src_{i}" for i in areas)
    sides = " UNION ALL ".join(f"SELECT *, {i} AS rank FROM src_{i}" for i in norms) or (
        "SELECT NULL::VARCHAR AS id, NULL::VARCHAR AS driving_side, 0 AS rank"
    )
    default = "1" if drive_on_right else "0"
    con.execute(
        f"""CREATE TEMP TABLE admins AS
        WITH extent AS (
          SELECT ST_MakeEnvelope(min(ST_XMin(geometry)) - {MARGIN}, min(ST_YMin(geometry)) - {MARGIN},
                                 max(ST_XMax(geometry)) + {MARGIN}, max(ST_YMax(geometry)) + {MARGIN})
                 AS box FROM segments),
        area AS (
          SELECT * FROM ({union}) WHERE true
          QUALIFY row_number() OVER (PARTITION BY division_id
                                     ORDER BY rank DESC, coalesce(is_territorial, false) DESC) = 1),
        side AS (
          SELECT id, driving_side FROM ({sides}) WHERE true
          QUALIFY row_number() OVER (PARTITION BY id ORDER BY rank DESC) = 1),
        cut AS (
          SELECT area.*, side.driving_side,
                 ST_CollectionExtract(ST_Intersection(area.geometry, extent.box), 3) AS shape
          FROM area CROSS JOIN extent LEFT JOIN side ON side.id = area.division_id
          WHERE ST_Intersects(area.geometry, extent.box))
        SELECT division_id AS key, subtype, country, {LEVELS_SQL} AS admin_level,
               CASE WHEN subtype = 'region' THEN split_part(region, '-', 2) ELSE country END
                 AS iso_code,
               name, name_en, driving_side, shape
        FROM cut WHERE NOT ST_IsEmpty(shape)"""
    )
    # Valhalla reads regions through an inner join to their country. A file
    # containing just orphan regions would also override the configured side.
    if not con.execute("SELECT 1 FROM admins WHERE admin_level = 2 LIMIT 1").fetchone():
        con.execute("DROP TABLE admins")
        return 0
    rows = con.execute(
        f"""COPY (SELECT a.key,
                   CASE WHEN a.admin_level = 4 THEN (
                     SELECT c.key FROM admins c WHERE c.admin_level = 2 AND c.country = a.country
                     ORDER BY c.subtype = 'country' DESC, c.key LIMIT 1) END AS parent,
                   a.admin_level, coalesce(a.iso_code, '') AS iso_code,
                   regexp_replace(trim(coalesce(a.name, '')), '[[:space:]]+', ' ', 'g') AS name,
                   regexp_replace(trim(coalesce(a.name_en, '')), '[[:space:]]+', ' ', 'g') AS name_en,
                   CASE coalesce(a.driving_side, (
                     SELECT c.driving_side FROM admins c
                     WHERE c.admin_level = 2 AND c.country = a.country AND c.driving_side IS NOT NULL
                     ORDER BY c.subtype = 'country' DESC, c.key LIMIT 1))
                     WHEN 'right' THEN 1 WHEN 'left' THEN 0 ELSE {default} END AS drive_on_right,
                   (a.country IN ({", ".join(f"'{c}'" for c in INTERSECTION_NAMES)}))::INT AS allow_intersection_names,
                   ST_AsText(ST_Multi(a.shape)) AS wkt
            FROM admins a ORDER BY a.admin_level, a.key) TO ? (FORMAT parquet, COMPRESSION zstd)""",
        [str(path)],
    ).fetchone()[0]
    con.execute(
        f"""INSERT INTO short_tons
            SELECT DISTINCT s.id FROM (
              SELECT id, ST_StartPoint(geometry) AS start FROM segments
              WHERE list_contains(flatten(list_transform(access_restrictions,
                      lambda r: list_transform(r."when".vehicle, lambda v: v.dimension))), 'weight')
            ) s JOIN admins a ON a.admin_level = 2 AND a.country IN ({", ".join(f"'{c}'" for c in SHORT_TONS)})
                 AND ST_Intersects(a.shape, s.start)"""
    )
    con.execute("DROP TABLE admins")
    return rows


LEVELS_SQL = "CASE subtype " + " ".join(f"WHEN '{k}' THEN {v}" for k, v in LEVELS.items()) + " END"


def coverage(con, out: Path) -> dict:
    """Check country polygons at both ends of a deterministic sample before splitting."""
    eligible = "FROM segments WHERE subtype IN ('road', 'water')"
    available = con.execute(f"SELECT count(*) {eligible}").fetchone()[0]
    con.execute(
        f"""CREATE TEMP TABLE admin_endpoints AS
            WITH sample AS (
                SELECT id, geometry {eligible} ORDER BY hash(id), id LIMIT 4096)
            SELECT id, unnest(['start', 'end']) AS which,
                   unnest([ST_StartPoint(geometry), ST_EndPoint(geometry)]) AS pt,
                   0 AS countries, 0 AS keep_right
            FROM sample"""
    )
    path = out / "admins.parquet"
    if path.is_file():
        # One constant geometry per statement lets DuckDB prepare it once for
        # all the sample points. Stream countries rather than collecting the world.
        with con.cursor() as reader:
            rows = reader.execute(
                """SELECT drive_on_right, wkt FROM read_parquet(?, hive_partitioning=false)
                   WHERE admin_level = 2""",
                [literal(path)],
            )
            while row := rows.fetchone():
                con.execute(
                    """UPDATE admin_endpoints SET countries = countries + 1,
                           keep_right = keep_right + ?
                       WHERE ST_Covers(ST_GeomFromText(?), pt)""",
                    row,
                )
    checked = con.execute("SELECT count(*) FROM admin_endpoints").fetchone()[0]
    counts = {
        "segments_available": available,
        "segments_sampled": checked // 2,
        "endpoints_checked": checked,
    }
    examples = {}
    for issue, condition in (
        ("without_country", "countries = 0"),
        ("multiple_countries", "countries > 1"),
        ("conflicting_driving_side", "keep_right > 0 AND keep_right < countries"),
    ):
        counts[issue], matches = con.execute(
            f"""SELECT count(*), min(struct_pack(segment_id := id, "end" := which,
                    lon := ST_X(pt), lat := ST_Y(pt)), 3)
                FROM admin_endpoints WHERE {condition}"""
        ).fetchone()
        if matches:
            examples[issue] = matches
    con.execute("DROP TABLE admin_endpoints")
    return {"counts": counts, "examples": examples}
