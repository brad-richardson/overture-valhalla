"""The Overture segment columns the transform reads, as defined by Overture's own models.

`USED` only names columns. Their types and allowed values come from the pydantic models in
https://github.com/OvertureMaps/schema, so a new release of those is all it takes to follow the schema.

Only `REQUIRED` columns must exist in a source. The rest are null-filled when absent, so a partial
dataset still loads. Connectors need no source of their own: a segment's `connectors` list says where
it joins other segments, and that is all routing needs.

docs/coverage.md says what each field becomes, and which fields have no Valhalla equivalent.
"""

from __future__ import annotations

import types
from collections.abc import Iterator, Sequence
from enum import Enum
from functools import cache
from typing import Annotated, Any, Literal, NewType, Union, get_args, get_origin

from pydantic import BaseModel, RootModel, TypeAdapter, ValidationError

# Keep the input filters aligned with the road and point classes handled by the worker.
ROAD_CLASSES = (
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
    "residential", "living_street", "service", "track", "pedestrian", "footway",
    "steps", "path", "cycleway", "bridleway", "unknown",
)  # fmt: skip
POINT_CLASSES = (
    "traffic_signals", "stop", "give_way", "gate", "lift_gate", "swing_gate", "bollard",
    "block", "chain", "cycle_barrier", "kissing_gate", "jersey_barrier", "toll_booth",
    "border_control", "barrier", "motorway_junction",
)  # fmt: skip

REQUIRED = ("connectors",)
USED = (
    "id", "subtype", "class", "subclass", "subclass_rules", "connectors", "names", "road_surface",
    "road_flags", "level_rules", "access_restrictions", "speed_limits", "prohibited_transitions",
    "routes", "destinations",
)  # fmt: skip

_NUMBERS = {
    "int8": "TINYINT", "int16": "SMALLINT", "int32": "INTEGER", "int64": "BIGINT",
    "uint8": "UTINYINT", "uint16": "USMALLINT", "uint32": "UINTEGER", "float32": "FLOAT",
    "float64": "DOUBLE",
}  # fmt: skip


@cache
def _fields() -> dict[str, list[Any]]:
    """Column name -> its annotation in each kind of segment that has it."""
    # Slow to import, and the worker processes do not need it.
    from overture.schema.transportation import Segment

    found: dict[str, list[Any]] = {}
    for model in _arms(Segment):
        for name, field in model.model_fields.items():
            annotation = field.annotation
            if field.metadata:
                annotation = Annotated[(annotation, *field.metadata)]
            found.setdefault(field.alias or name, []).append(annotation)
    return found


@cache
def columns() -> dict[str, str]:
    """The columns we read and their DuckDB types."""
    return {name: _widest(map(_sql, _fields()[name])) for name in USED}


def problem(column: str, value: Any) -> str | None:
    """What Overture's models say is wrong with a value, or None if it is fine."""
    first = None
    for adapter in _adapters(column):
        try:
            adapter.validate_python(value)
            return None
        except ValidationError as exc:
            error = exc.errors(include_url=False)[0]
            where = ".".join(str(x) for x in error["loc"] if not isinstance(x, int))
            first = first or (f"{where}: " if where else "") + error["msg"]
    return first


@cache
def _adapters(column: str) -> list[TypeAdapter]:
    return [TypeAdapter(annotation) for annotation in _fields()[column]]


def _arms(annotation: Any) -> Iterator[Any]:
    """The types in a union, however it is wrapped."""
    while get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    if get_origin(annotation) in (Union, types.UnionType):
        for arm in get_args(annotation):
            yield from _arms(arm)
    else:
        yield annotation


def _widest(found: Iterator[str]) -> str:
    # Roads, ferries and rails can share a column. Where they differ, one has more fields.
    return max(found, key=len)


def _struct(models: list[type[BaseModel]]) -> str:
    fields: dict[str, list[str]] = {}
    for model in models:
        for name, field in model.model_fields.items():
            annotation = field.annotation
            if field.metadata:
                annotation = Annotated[(annotation, *field.metadata)]
            fields.setdefault(field.alias or name, []).append(_sql(annotation))
    return "STRUCT(" + ", ".join(f'"{k}" {_widest(v)}' for k, v in fields.items()) + ")"


def _sql(t: Any) -> str:
    """The DuckDB type that holds a pydantic annotation."""
    if name := _NUMBERS.get(getattr(t, "__name__", "")):
        return name
    if isinstance(t, NewType):
        return _sql(t.__supertype__)
    if hasattr(t, "__value__"):  # a `type X = ...` alias, which Python 3.11 does not have
        return _sql(t.__value__)
    origin, args = get_origin(t), get_args(t)
    if origin is Annotated:
        return _sql(args[0])
    if origin in (Union, types.UnionType):
        # Overture marks an optional field with a "missing" sentinel, where others use None.
        arms = [a for a in args if a is not type(None) and not _is_sentinel(a)]
        if len(arms) == 1:
            return _sql(arms[0])
        models = [m for a in arms for m in _arms(a)]
        if all(isinstance(m, type) and issubclass(m, BaseModel) for m in models):
            return _struct(models)
        return _widest(map(_sql, arms))
    if origin is Literal:
        return "VARCHAR"
    if origin is dict:
        return f"MAP({_sql(args[0])}, {_sql(args[1])})"
    if origin in (list, tuple, Sequence):
        return _sql(args[0]) + "[]"
    if isinstance(t, type):
        if issubclass(t, RootModel):
            return _sql(t.model_fields["root"].annotation)
        if issubclass(t, BaseModel):
            return _struct([t])
        for python, sql in ((Enum, "VARCHAR"), (str, "VARCHAR"), (bool, "BOOLEAN"),
                            (int, "BIGINT"), (float, "DOUBLE")):  # fmt: skip
            if issubclass(t, python):
                return sql
    raise TypeError(f"no DuckDB type for {t!r}")


def _is_sentinel(t: Any) -> bool:
    return not isinstance(t, type) and get_origin(t) is None and "MISSING" in repr(t)
