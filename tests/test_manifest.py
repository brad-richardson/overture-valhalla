"""A numeric way ID is meaningful only in the build that assigned it."""

import hashlib
import io
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest
from conftest import road

from overture_valhalla import cli, lookup
from overture_valhalla.loader import build
from overture_valhalla.sql import literal, quote

LINE = [(0, 0), (0.001, 0)]
ENDS = [("a", 0.0), ("b", 1.0)]
TRIP = {"trip": {"legs": [{"shape": "???o}@"}]}}


def test_manifest_matches_inputs_and_keeps_sql_private(project, tmp_path):
    config, out = project(
        roads=[road("west", LINE, ENDS)], edits=[{"id": "west", "class": "track"}]
    )
    config.write_text('setup = ["SELECT 1 AS private_sql"]\n' + config.read_text())
    build(config, out)
    text = (out / "manifest.json").read_text()
    data = json.loads(text)
    assert "private_sql" not in text and str(tmp_path) not in text
    assert data["config_sha256"] == hashlib.sha256(config.read_bytes()).hexdigest()
    assert data["options"]["drive_on_right"]
    assert data["versions"]["duckdb"]
    assert data["sources"][1]["type"] == "overlay"
    assert (
        data["sources"][1]["sha256"]
        == hashlib.sha256((tmp_path / "edits.parquet").read_bytes()).hexdigest()
    )
    assert data["build_id"] == lookup.map_id(out / "way_map.parquet")
    assert 0 < data["build_id"] < 2**53

    script = Path(__file__).parents[1] / "docker/build_manifest.py"
    settings = tmp_path / "valhalla.json"
    settings.write_text('{"mjolnir":{"timezone":"","concurrency":4}}')
    target = tmp_path / "tiles.json"

    def verify():
        return subprocess.run(
            [sys.executable, script, out, settings, target],
            check=False,
            env={**os.environ, "VALHALLA_VERSION": "3.9.3", "SIGNS": "1"},
            capture_output=True,
            text=True,
        )

    verify().check_returncode()
    assert json.loads(settings.read_text())["mjolnir"]["dataset_id"] == data["build_id"]
    assert json.loads(target.read_text())["tiles"] == {
        "timezones": False,
        "threads": 4,
        "signs": True,
    }
    extra = out / "ways.9999.tsv"
    extra.touch()
    assert verify().returncode != 0
    extra.unlink()
    report = out / "inferences.parquet"
    original = report.read_bytes()
    report.write_bytes(b"swapped")
    failed = verify()
    assert failed.returncode and report.name in failed.stderr
    report.write_bytes(original)
    (out / "way_map.parquet").write_bytes(b"swapped")
    failed = verify()
    assert failed.returncode and "way_map.parquet" in failed.stderr


def test_same_way_id_from_another_build_is_refused(project, tmp_path):
    maps = []
    for name in ("east", "west"):
        config, _ = project(roads=[road(name, LINE, ENDS)])
        build(config, tmp_path / name)
        maps.append(tmp_path / name / "way_map.parquet")

    def call(action, body):
        assert action == "trace_attributes"
        assert "osm_changeset" in body["filters"]["attributes"]
        return {"osm_changeset": lookup.map_id(maps[0]), "edges": [{"way_id": 1}]}

    assert lookup.segments(call, maps[0], TRIP)[0]["id"] == "east"
    with pytest.raises(lookup.ValhallaError, match="does not match"):
        lookup.segments(call, maps[1], TRIP)


@pytest.mark.parametrize("other", [None, 124])
def test_every_leg_must_match_the_map(other):
    ids = iter([123, other])

    def call(action, body):
        value = next(ids)
        return {"edges": [{"way_id": 1}], **({"osm_changeset": value} if value else {})}

    with pytest.raises(lookup.ValhallaError, match="does not match"):
        lookup.ways(call, {"trip": {"legs": TRIP["trip"]["legs"] * 2}}, build_id=123)


def test_an_old_map_needs_a_rebuild(tmp_path):
    old = tmp_path / "old.parquet"
    with duckdb.connect() as con:
        con.execute("COPY (SELECT 1 AS way_id) TO ? (FORMAT parquet)", [str(old)])
    with pytest.raises(lookup.ValhallaError, match="--no-segments"):
        lookup.map_id(old)


def test_route_without_lookup_makes_only_one_request(monkeypatch, capsys):
    def call(action, body):
        assert action == "route"
        return TRIP

    monkeypatch.setattr(cli, "http", lambda url: call)
    monkeypatch.setattr("sys.argv", ["x", "route", "0", "0", "1", "1", "--json", "--no-segments"])
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out) == TRIP


def test_route_defaults_to_the_local_map(monkeypatch, capsys):
    def check_map(call, path, points, mode):
        assert path == Path("build/way_map.parquet")
        return TRIP

    monkeypatch.setattr(cli, "route", check_map)
    monkeypatch.setattr("sys.argv", ["x", "route", "0", "0", "1", "1", "--json"])
    assert cli.main() == 0


def test_lookup_ignores_partition_names_when_a_map_is_moved(project, tmp_path):
    config, out = project(roads=[road("actual", LINE, ENDS)])
    build(config, out)
    moved = tmp_path / "a[1]" / "segment_id=wrong" / "source=wrong" / "way_map.parquet"
    moved.parent.mkdir(parents=True)
    (out / "way_map.parquet").rename(moved)

    def call(action, body):
        return {"osm_changeset": lookup.map_id(moved), "edges": [{"way_id": 1}]}

    (segment,) = lookup.segments(call, moved, TRIP)
    assert (segment["id"], segment["source"]) == ("actual", "roads")


def test_native_adapter_orders_shapes_by_explicit_keys(project, tmp_path):
    from overture_valhalla import manifest, records

    config, out = project(
        roads=[
            road("a", LINE, ENDS),
            road("b", [(0.001, 0), (0.002, 0), (0.003, 0)], [("b", 0.0), ("c", 1.0)]),
        ]
    )
    build(config, out)
    assert not list(out.glob("*.tsv"))
    plan = json.loads((out / "manifest.json").read_text())
    assert plan["format"] == 4
    for key in ("ways", "waynodes"):
        path = out / f"{key}.0000.parquet"
        temp = tmp_path / key
        duckdb.execute(
            f"COPY (FROM read_parquet(?) ORDER BY ALL DESC) TO {quote(temp)} (FORMAT parquet)",
            [literal(path)],
        )
        temp.replace(path)
        plan["files"][path.name] = manifest.digest(path)
    (out / "manifest.json").write_text(json.dumps(plan))
    settings = tmp_path / "valhalla.json"
    settings.write_text('{"mjolnir":{"timezone":"","concurrency":4}}')
    script = Path(__file__).parents[1] / "docker/build_manifest.py"
    command = [sys.executable, script, out, settings, tmp_path / "tiles.json", "--stream"]
    env = {**os.environ, "VALHALLA_VERSION": "3.9.3"}
    stream = subprocess.check_output(command, env=env)
    assert not list(tmp_path.rglob("*.tsv"))
    before, nodes = stream.split(b"1\nwaynodes-v1\n")
    assert before.split(b"\n\n")[2].splitlines()[1].endswith(b"\tdrive_on_right")
    assert struct.unpack_from("<I", nodes) == (5,)
    assert struct.unpack_from("<5q5i", nodes, 4) == (1, 1, 2, 2, 2, 0, 1, 0, 1, 2)
    assert nodes[4 + 5 * 40 :].startswith(bytes(4) + b"1\nway_id\ttype")
    # Repeated COPY to a regular file would lose all but the last part.
    with (tmp_path / "wrong").open("wb") as redirect:
        result = subprocess.run(
            command, check=False, env=env, stdout=redirect, stderr=subprocess.PIPE
        )
        assert result.returncode and b"Pipe --stream" in result.stderr
        assert redirect.tell() == 0
    (out / "waynodes.0000.parquet").unlink()
    with pytest.raises(OSError, match="incomplete waynodes"):
        records.files(out, "waynodes")


@pytest.mark.parametrize("export_map", [False, True])
def test_rejected_times_preserve_duplicates_and_require_the_matching_build(
    project, tmp_path, export_map
):
    script = Path(__file__).parents[1] / "docker/build_manifest.py"
    config, _ = project(roads=[road("01\tvia\nβ", LINE, ENDS)])
    out = tmp_path / "a[1]" / "source=wrong"
    build(config, out, export_map=export_map)
    other = tmp_path / "other"
    build(config, other)
    settings = tmp_path / "valhalla.json"
    settings.write_text('{"mjolnir":{"timezone":"","concurrency":4}}')
    target = tmp_path / "tiles.json"
    subprocess.run(
        [sys.executable, script, out, settings, target],
        env={**os.environ, "VALHALLA_VERSION": "3.9.3"},
        check=True,
    )
    rejected = tmp_path / "rejected"
    command = [sys.executable, script, "--rejected", rejected, target]
    rejected.write_text("access\t1\tsunset\n" * 2 + "restrictions\t1\tdusk\n")
    before = target.read_bytes()
    result = subprocess.run([*command, other], check=False, capture_output=True)
    assert result.returncode and b"does not match" in result.stderr
    assert target.read_bytes() == before
    subprocess.run([*command, out], check=True)
    key = {"way_id": 1, "source": "roads", "segment_id": "01\tvia\nβ"}
    assert json.loads(target.read_text())["tiles"]["rejected_times"] == [
        {**key, "table": "access", "during": "sunset"},
        {**key, "table": "access", "during": "sunset"},
        {**key, "table": "restrictions", "during": "dusk"},
    ]
    rejected.write_text("speeds\t42\tsunset\n")
    result = subprocess.run([*command, out], check=False, capture_output=True)
    assert result.returncode and b"one segment per rejected way" in result.stderr


@pytest.mark.parametrize(
    "filename",
    [
        "ways.2026.parquet",
        "points.0.parquet",
        "admins.parquet",
        "way_map.parquet",
        "ways.extra.parquet",
    ],
)
def test_build_preserves_unmanaged_input_files(project, filename):
    from overture_valhalla.loader import SchemaError

    cfg, out = project(roads=[road("one", LINE, ENDS)])
    out.mkdir()
    (out / filename).write_bytes(b"source")
    with pytest.raises(SchemaError, match="unmanaged"):
        build(cfg, out)
    assert list(out.iterdir()) == [out / filename]
    assert (out / filename).read_bytes() == b"source"


def test_rebuild_removes_only_managed_legacy_files(project):
    from overture_valhalla.loader import SchemaError

    cfg, out = project(roads=[road("one", LINE, ENDS)])
    out.mkdir()
    (out / "report.tsv").write_text("keep")
    (out / "ways.0000.tsv").write_text("old")
    legacy = {"format": 1, "files": {"ways.0000.tsv": hashlib.sha256(b"old").hexdigest()}}
    (out / "manifest.json").write_text(json.dumps(legacy))
    build(cfg, out)
    assert (out / "report.tsv").read_text() == "keep"
    assert not (out / "ways.0000.tsv").exists()
    info = (out / "manifest.json").read_bytes()
    (out / "ways.0000.parquet").write_bytes(b"changed")
    with pytest.raises(SchemaError, match="modified"):
        build(cfg, out)
    assert (out / "manifest.json").read_bytes() == info
    assert (out / "ways.0000.parquet").read_bytes() == b"changed"


def test_format_three_is_readable_without_new_report_or_separate_map(project, tmp_path):
    config, out = project(roads=[road("older", LINE, ENDS)])
    build(config, out, export_map=False)
    path = out / "manifest.json"
    data = json.loads(path.read_text())
    data["format"] = 3
    del data["files"]["inferences.parquet"], data["coverage"]["inferences_by_reason"]
    (out / "inferences.parquet").unlink()
    path.write_text(json.dumps(data))
    with lookup.open_map(out) as mapping:
        assert mapping.read({1}, details=True) == [(1, "older", "roads", 0, 1)]
    script = Path(__file__).parents[1] / "docker/build_manifest.py"
    settings = tmp_path / "settings.json"
    settings.write_text('{"mjolnir":{"timezone":"","concurrency":4}}')
    subprocess.run(
        [sys.executable, script, out, settings, tmp_path / "tiles.json"],
        check=True,
        env={**os.environ, "VALHALLA_VERSION": "3.9.3"},
    )
    build(config, out)
    assert (out / "inferences.parquet").exists()


def test_format_two_folder_remains_readable(project, tmp_path):
    from overture_valhalla import compare, manifest

    config, out = project(roads=[road("older", LINE, ENDS)])
    build(config, out)
    plan = json.loads((out / "manifest.json").read_text())
    way = out / "ways.0000.parquet"
    temp = tmp_path / "legacy"
    duckdb.execute(
        f"""COPY (SELECT * EXCLUDE (source, segment_id, from_frac, to_frac)
               FROM read_parquet(?)) TO {quote(temp)} (FORMAT parquet)""",
        [literal(way)],
    )
    temp.replace(way)
    plan["format"] = 2
    del plan["files"]["inferences.parquet"], plan["coverage"]["inferences_by_reason"]
    (out / "inferences.parquet").unlink()
    del plan["workers"], plan["routing_rules"]
    plan["files"][way.name] = manifest.digest(way)
    (out / "manifest.json").write_text(json.dumps(plan))
    with lookup.open_map(out) as mapping:
        assert mapping.build_id == plan["build_id"]
        assert mapping.read({1}, details=True) == [(1, "older", "roads", 0, 1)]
    assert "older" in compare.Build(out).segments({"older"}, "auto")
    # Legacy native diagnostics must check the embedded map ID too.
    script = Path(__file__).parents[1] / "docker/build_manifest.py"
    rejected = tmp_path / "rejected"
    rejected.write_text("access\t1\tsunset\n")
    tiles = tmp_path / "tiles.json"
    command = [sys.executable, script, "--rejected", rejected, tiles, out]
    tiles.write_text(json.dumps({**plan, "tiles": {}}))
    subprocess.run(command, check=True)
    assert json.loads(tiles.read_text())["tiles"]["rejected_times"][0]["segment_id"] == "older"
    plan["build_id"] += 1
    (out / "manifest.json").write_text(json.dumps(plan))
    with pytest.raises(lookup.ValhallaError, match="does not match"):
        lookup.map_id(out)
    tiles.write_text(json.dumps({**plan, "tiles": {}}))
    failed = subprocess.run(command, check=False, capture_output=True)
    assert failed.returncode and b"Way map does not match" in failed.stderr


def test_omitting_export_replaces_old_map_and_keeps_attribution(project):
    from overture_valhalla import compare

    config, out = project(roads=[road("west", LINE, ENDS)])
    build(config, out)
    build(config, out, export_map=False)
    assert not (out / "way_map.parquet").exists()
    with lookup.open_map(out) as mapping:
        assert mapping.read({1}, details=True) == [(1, "west", "roads", 0, 1)]
    assert "west" in compare.Build(out).segments({"west"}, "auto")


def test_typed_way_nodes(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "docker"))
    from build_manifest import way_nodes

    def rows(count, substitutions=""):
        return duckdb.sql(f"""
            SELECT * {substitutions} FROM (
                SELECT 12345678901::BIGINT way_id, i::INTEGER shape_index, i node_id,
                       -70.25::DOUBLE lon, 42.5::DOUBLE lat, 1 AS intersection
                FROM range({count}) t(i))""")

    stream = io.BytesIO()
    way_nodes(rows(0), stream)
    assert stream.getvalue() == b"waynodes-v1\n" + bytes(4)
    stream = io.BytesIO()
    way_nodes(rows(300000), stream)
    stream.seek(0)
    assert stream.readline() == b"waynodes-v1\n"
    seen = 0
    while count := struct.unpack("<I", stream.read(4))[0]:
        assert count <= 1_048_576
        for fmt, first in zip("qiqddi", [12345678901, seen, seen, -70.25, 42.5, 1]):
            values = stream.read(struct.calcsize(fmt) * count)
            assert struct.unpack_from("<" + fmt, values) == (first,)
        seen += count
    assert seen == 300000 and not stream.read()
    for expr in ("NULL::DOUBLE AS lon", "42::INTEGER AS lon"):
        with pytest.raises(ValueError, match="waynodes"):
            way_nodes(rows(1, f"REPLACE ({expr})"), io.BytesIO())
    with pytest.raises(ValueError, match="waynodes"):
        way_nodes(rows(0, "EXCLUDE (lon)"), io.BytesIO())


def test_time_zone_input_is_checked_before_streaming(project, tmp_path):
    import sqlite3

    config, out = project(roads=[road("z", LINE, ENDS)])
    build(config, out)
    db = tmp_path / "zones.sqlite"
    settings, target = tmp_path / "valhalla.json", tmp_path / "tiles.json"
    settings.write_text(json.dumps({"mjolnir": {"timezone": str(db), "concurrency": 1}}))
    script = Path(__file__).parents[1] / "docker/build_manifest.py"
    cmd = [sys.executable, script, out, settings, target, "--stream"]
    env = {**os.environ, "VALHALLA_VERSION": "3.9.3"}
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE tz_world (TZID TEXT, geom BLOB)")
    bad = subprocess.run(cmd, env=env, capture_output=True, check=False)
    assert bad.returncode and not bad.stdout and b"Empty time zone" in bad.stderr
    assert not target.exists()
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO tz_world VALUES ('Europe/London', X'01')")
    subprocess.check_output(cmd, env=env)
    tiles = json.loads(target.read_text())["tiles"]
    assert tiles["timezone_sha256"] == hashlib.sha256(db.read_bytes()).hexdigest()
    assert "coverage" not in tiles
