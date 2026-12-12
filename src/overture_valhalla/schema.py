"""The subset of the Overture segment schema that car routing needs.

Only `required` columns must exist in a source. Everything in `optional` is
null-filled when absent, so a partial or hand-made dataset still loads.

There is no connector type: a segment's own `connectors` list says where it
joins other segments, and that is all routing needs.
"""

WHEN = (
    'STRUCT(during VARCHAR, heading VARCHAR, "using" VARCHAR[], recognized VARCHAR[], '
    '"mode" VARCHAR[], vehicle STRUCT(dimension VARCHAR, comparison VARCHAR, "value" DOUBLE, '
    "unit VARCHAR)[])"
)

REQUIRED = {
    "class": "VARCHAR",
    "connectors": 'STRUCT(connector_id VARCHAR, "at" DOUBLE)[]',
}
OPTIONAL = {
    "subtype": "VARCHAR",
    "subclass": "VARCHAR",
    "names": 'STRUCT("primary" VARCHAR)',
    "road_surface": 'STRUCT("value" VARCHAR, "between" DOUBLE[])[]',
    "road_flags": 'STRUCT("values" VARCHAR[], "between" DOUBLE[])[]',
    "access_restrictions": f'STRUCT(access_type VARCHAR, "when" {WHEN}, "between" DOUBLE[])[]',
    "speed_limits": 'STRUCT(max_speed STRUCT("value" DOUBLE, unit VARCHAR), '
    f'"when" {WHEN}, "between" DOUBLE[])[]',
    "prohibited_transitions": "STRUCT(sequence STRUCT(connector_id VARCHAR, segment_id VARCHAR)[], "
    f'final_heading VARCHAR, "when" {WHEN}, "between" DOUBLE[])[]',
}
