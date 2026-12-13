"""The Overture segment columns the transform reads.

Only `REQUIRED` columns must exist in a source. Everything in `OPTIONAL` is null-filled when
absent, so a partial dataset still loads. Connectors need no source of their own: a segment's
`connectors` list says where it joins other segments, and that is all routing needs.

docs/coverage.md says what each field becomes, and which fields have no Valhalla equivalent.
"""

WHEN = (
    'STRUCT(during VARCHAR, heading VARCHAR, "using" VARCHAR[], recognized VARCHAR[], '
    '"mode" VARCHAR[], vehicle STRUCT(dimension VARCHAR, comparison VARCHAR, "value" DOUBLE, '
    "unit VARCHAR)[])"
)
SPEED = 'STRUCT("value" DOUBLE, unit VARCHAR)'

REQUIRED = {
    "connectors": 'STRUCT(connector_id VARCHAR, "at" DOUBLE)[]',
}
OPTIONAL = {
    "subtype": "VARCHAR",
    "class": "VARCHAR",  # required for roads; ferries have none
    "subclass": "VARCHAR",
    "subclass_rules": 'STRUCT("value" VARCHAR, "between" DOUBLE[])[]',
    "names": 'STRUCT("primary" VARCHAR, rules STRUCT(variant VARCHAR, "language" VARCHAR, '
    '"value" VARCHAR, "between" DOUBLE[], side VARCHAR)[])',
    "road_surface": 'STRUCT("value" VARCHAR, "between" DOUBLE[])[]',
    "road_flags": 'STRUCT("values" VARCHAR[], "between" DOUBLE[])[]',
    "level_rules": 'STRUCT("value" INTEGER, "between" DOUBLE[])[]',
    "access_restrictions": f'STRUCT(access_type VARCHAR, "when" {WHEN}, "between" DOUBLE[])[]',
    "speed_limits": f"STRUCT(min_speed {SPEED}, max_speed {SPEED}, is_max_speed_variable BOOLEAN, "
    f'"when" {WHEN}, "between" DOUBLE[])[]',
    "prohibited_transitions": "STRUCT(sequence STRUCT(connector_id VARCHAR, segment_id VARCHAR)[], "
    f'final_heading VARCHAR, "when" {WHEN}, "between" DOUBLE[])[]',
    "routes": 'STRUCT(network VARCHAR, "ref" VARCHAR, "between" DOUBLE[])[]',
    "destinations": 'STRUCT(labels STRUCT("value" VARCHAR, "type" VARCHAR)[], symbols VARCHAR[], '
    "to_segment_id VARCHAR, to_connector_id VARCHAR, final_heading VARCHAR)[]",
}
