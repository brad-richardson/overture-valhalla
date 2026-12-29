"""Describe access patterns in each input, independently of the conversion rules."""

# Keep the work local to each segment. In particular, don't explode all the rules
# into a table and sort or group them by id for a large build.
_RULES = """
WITH inputs AS (
    SELECT id, subtype, coalesce(len(access_restrictions), 0) > 0 AS has_rules,
           list_filter(access_restrictions, lambda r:
               (r."between" IS NULL OR r."between" = [0, 1])
               AND r."when".during IS NULL) AS whole
    FROM src_{rank} WHERE subtype IN ('road', 'water')
), patterns AS (
    SELECT id, subtype, has_rules,
           list_transform(whole, lambda r, i: struct_pack(
               pos := i,
               denied := r.access_type = 'denied',
               directed := r."when".heading IS NOT NULL,
               modes := r."when".mode,
               vehicle := r."when".vehicle,
               purpose := r."when"."using" IS NOT NULL OR r."when".recognized IS NOT NULL,
               private := list_contains(r."when".recognized, 'as_private'),
               destination := list_contains(r."when"."using", 'at_destination')
           )) AS rules
    FROM inputs
), positions AS (
    SELECT id, subtype, has_rules,
           [r FOR r IN rules IF r.denied AND NOT r.purpose] AS bans,
           [r FOR r IN rules IF NOT r.denied AND NOT r.directed AND r.vehicle IS NULL] AS grants
    FROM patterns
), candidates AS (
    SELECT id, subtype, has_rules,
           [r FOR r IN bans IF r.directed AND r.vehicle IS NULL] AS directional,
           list_min([r.pos FOR r IN bans IF NOT r.directed AND r.modes IS NULL
                     AND r.vehicle IS NULL]) AS first_denial,
           list_min([r.pos FOR r IN bans IF r.modes IS NULL AND
                     len(list_filter(r.vehicle, lambda v: starts_with(v.comparison, 'greater'))) > 0])
                     AS first_limit,
           list_max([r.pos FOR r IN grants IF r.modes IS NULL OR r.modes <> ['foot']])
                     AS last_allowance,
           list_min([r.pos FOR r IN grants IF r.modes IS NULL AND r.private]) AS first_private,
           list_min([r.pos FOR r IN grants IF r.modes IS NULL AND r.destination]) AS first_destination
    FROM positions
)
"""

# A match describes the order or presence of rules, not the resulting access.
_ROADS = {
    "directional_no_mode": "len([r FOR r IN directional IF r.modes IS NULL]) > 0",
    "directional_with_mode": "len([r FOR r IN directional IF r.modes IS NOT NULL]) > 0",
    "directional_motor_vehicle_only": "len([r FOR r IN directional IF r.modes = ['motor_vehicle']]) > 0",
    "directional_before_allowance": """
        list_min([r.pos FOR r IN directional IF r.modes IS NULL]) < last_allowance""",
    "limit_before_allowance": "first_limit < last_allowance",
    "private_allowance": "first_private IS NOT NULL",
    "private_without_prior_denial": """
        first_private IS NOT NULL AND (first_denial IS NULL OR first_private < first_denial)""",
    "destination_allowance": "first_destination IS NOT NULL",
    "destination_without_prior_denial": """
        first_destination IS NOT NULL AND
        (first_denial IS NULL OR first_destination < first_denial)""",
}


def access(con, rank: int) -> dict:
    """Count each segment once per check and keep a bounded, reproducible sample."""
    counts = {
        "roads": "subtype = 'road'",
        "roads_with_rules": "subtype = 'road' AND has_rules",
        "water_segments": "subtype = 'water'",
        "water_segments_with_rules": "subtype = 'water' AND has_rules",
    }
    checks = {key: f"subtype = 'road' AND ({test})" for key, test in _ROADS.items()}
    totals = [f"count(*) FILTER ({test})" for test in (counts | checks).values()]
    samples = [f"min(id, 3) FILTER ({test})" for test in checks.values()]
    sql = _RULES.format(rank=rank) + "SELECT " + ", ".join(totals + samples) + " FROM candidates"
    row = con.execute(sql).fetchone()
    return {
        "counts": dict(zip(counts | checks, row[: len(totals)], strict=True)),
        "examples": {key: ids for key, ids in zip(checks, row[len(totals) :], strict=True) if ids},
    }
