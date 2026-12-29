"""Exercise the packaged converter through the public Python and CLI entry points."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from types import SimpleNamespace

import pytest
from conftest import deny, parquet, point, road
from test_boundaries import interchange
from test_build import ENDS, LINE

from overture_valhalla import checkpoint, cli, loader, manifest, rust


@pytest.fixture
def native():
    return rust.Rust.installed()


def test_missing_worker_stops_before_publication(project, monkeypatch, capsys):
    cfg, out = project(mine=[road("1", LINE, ENDS)])

    def missing():
        raise FileNotFoundError("ov-worker")

    monkeypatch.setattr(rust.Rust, "installed", missing)
    monkeypatch.setattr(sys, "argv", ["ov", "build", str(cfg), "--out", str(out)])
    assert cli.main() == 1
    assert "reinstall overture-valhalla" in capsys.readouterr().err
    assert not out.exists()


def test_build_resume_and_concurrent_retries(native, project, tmp_path, monkeypatch):
    cfg, out = project(mine=interchange(), side="left", options="alternate_names = true")
    plan, cache = tmp_path / "plan", tmp_path / "cache"
    monkeypatch.setattr(loader, "PART", 1)
    monkeypatch.setattr(loader, "cores", lambda: 2)

    def call(*args):
        monkeypatch.setattr(sys, "argv", ["ov", *map(str, args)])
        assert cli.main() == 0

    call("build", cfg, "--out", out, "--checkpoint", plan)
    expected = json.loads((out / "manifest.json").read_text())
    assert expected["workers"] == [native.producer]
    assert native.producer["version"] == f"{rust.VERSION}+{manifest.digest(native.path)}"
    assert expected["coverage"]["counts"]["turn restrictions"] == 1
    direct, cached = tmp_path / "direct", tmp_path / "cached"
    loader.resume(plan, direct)
    first = loader.convert_part(plan, 0, cache)
    call("convert-part", plan, 0, "--parts", cache)
    assert checkpoint.read_part(cache / "0000", checkpoint.read(plan), 0) == first
    with ThreadPoolExecutor(2) as pool:
        convert = partial(loader.convert_part, plan, cache=cache)
        one, two = pool.map(convert, [3, 3])
    assert one == two
    assert one["producer"] == native.producer
    call("resume", plan, "--parts", cache, "--out", cached)
    for other in [direct, cached]:
        actual = json.loads((other / "manifest.json").read_text())
        assert actual["workers"] == [native.producer]
        assert actual["coverage"] == expected["coverage"]
        assert actual["files"].keys() == expected["files"].keys()
        for file in actual["files"]:
            assert parquet(out / file) == parquet(other / file), file

    (cache / "0003/ways.0003.parquet").write_bytes(b"damaged")
    with pytest.raises(loader.SchemaError, match="damaged"):
        convert(3)


@pytest.mark.parametrize("prefix", ["", "1"])
def test_unicode_route_numbers_follow_running_python(project, prefix):
    # Kawi digits first appeared in Unicode 15. Python 3.11 uses Unicode 14.
    routes = [
        {"network": "US:I", "ref": ref, "between": None}
        for ref in ["10", "\U00011f52", "٣", "²", "１"]
    ]
    exits = point(
        "motorway_junction", LINE[1], ref__left=prefix + "\U00011f52", ref__right="Sydney"
    )
    connectors = [ENDS[0], ("junction", 0.5), ENDS[1]]
    cfg, out = project(mine=[road("1", LINE, connectors, routes=routes)], points=[exits])
    loader.build(cfg, out)
    ways = parquet(out / "ways.0000.parquet")
    kawi = "\U00011f52"
    if kawi.isdecimal():
        assert len(ways) == 2
        expected = f"I １;I {kawi};I ٣;I 10;I ²"
    else:
        assert len(ways) == 1
        expected = f"I １;I ٣;I 10;I ²;{kawi}"
    assert {way["ref"] for way in ways} == {expected}


def test_reject_incompatible_binary(project, tmp_path, monkeypatch):
    cfg, out = project(mine=[road("1", LINE, ENDS)])
    plan, cache = tmp_path / "plan", tmp_path / "cache"
    loader.build(cfg, plan, prepare_only=True)
    with monkeypatch.context() as m:
        m.setattr(rust.records, "ROUTING_RULES", 999)
        with pytest.raises(loader.SchemaError, match="incompatible worker protocol"):
            loader.build(cfg, out)
        assert not out.exists()

    def stale(*args, **kwargs):
        return SimpleNamespace(returncode=0, stdout=b'{"protocol": -1}')

    monkeypatch.setattr(rust.subprocess, "run", stale)
    with pytest.raises(loader.SchemaError, match="incompatible ov-worker"):
        loader.convert_part(plan, 0, cache)
    assert not list(cache.iterdir())


def test_wrong_way_count_stops_publication(project, tmp_path, monkeypatch):
    cfg, out = project(mine=[road("1", LINE, ENDS)])
    plan, cache = tmp_path / "plan", tmp_path / "cache"
    loader.build(cfg, plan, prepare_only=True)
    original = rust.Rust.__call__

    def incorrect(*args, **kwargs):
        batch = original(*args, **kwargs)
        batch.counts["ways"] += 1
        return batch

    monkeypatch.setattr(rust.Rust, "__call__", incorrect)
    with pytest.raises(loader.SchemaError, match="incompatible way IDs"):
        loader.build(cfg, out)
    assert not out.exists()
    with pytest.raises(loader.SchemaError, match="incompatible way IDs"):
        loader.convert_part(plan, 0, cache)
    assert not list(cache.iterdir())


@pytest.mark.parametrize(
    "dimension,unit,value",
    [
        ("height", "m", 1e24),
        ("height", "m", float("inf")),
        ("weight", "t", 9e16),  # fits in tonnes, overflows after conversion to short tons
    ],
)
def test_reject_vehicle_limit_overflow(project, tmp_path, monkeypatch, dimension, unit, value):
    vehicle = {"dimension": dimension, "value": value, "unit": unit, "comparison": "greater_than"}
    row = road("1", LINE, ENDS, access_restrictions=[deny(vehicle=[vehicle])])
    cfg, plan = project(mine=[row])
    if dimension == "weight":

        def in_us(con, *args):
            con.execute("CREATE TABLE short_tons AS SELECT '1' AS id")
            return 0

        monkeypatch.setattr(loader.admins, "export", in_us)
    loader.build(cfg, plan, prepare_only=True)
    cache = tmp_path / "cache"
    with pytest.raises(loader.SchemaError, match="vehicle limit outside BIGINT range"):
        loader.convert_part(plan, 0, cache)
    assert not list(cache.iterdir())


def test_shared_checkpoint_and_split_assembly(native, project, tmp_path, monkeypatch):
    from test_objects import Client

    from overture_valhalla.pipeline import Local, Store

    cfg, out = project(mine=interchange())
    monkeypatch.setattr(loader, "PART", 1)
    local = Local(tmp_path / "plan", tmp_path / "cache")
    plan_id, count = local.prepare(cfg)
    store = Store(Client(), "test", "jobs")
    assert store.publish(local.plan) == (plan_id, count)
    control = tmp_path / "control"
    local.assemble(plan_id, [local.convert(plan_id, i) for i in range(count)], control)
    remote = [store.convert(plan_id, i) for i in range(count)]
    # An independent scheduler derives the same receipt for the same input.
    other = Local(local.plan, tmp_path / "independent")
    assert other.convert(plan_id, 1) == remote[1]
    assert store.convert(plan_id, 0) == remote[0]

    # The resolver and writer need no conversion.
    monkeypatch.setattr(loader, "_worker", lambda: pytest.fail("unexpected conversion"))
    store.materialize(store.resolve(plan_id, reversed(remote)), out)
    expected, actual = [json.loads((f / "manifest.json").read_text()) for f in (control, out)]
    assert actual["workers"] == expected["workers"] == [native.producer]
    assert actual["coverage"] == expected["coverage"]
    assert actual["files"].keys() == expected["files"].keys()
    for name in actual["files"]:
        assert parquet(out / name) == parquet(control / name), name


def test_worker_access_and_python_turn_resolver_share_mode_bits(project):
    from test_build import modes, ways

    from overture_valhalla.rules import EVERYONE, MODES, modes_of

    # A road restriction and a turn restriction must name exactly the same users.
    cfg, out = project(
        roads=[road(mode, LINE, ENDS, access_restrictions=[deny(mode=[mode])]) for mode in MODES]
    )
    loader.build(cfg, out)
    got = {way["segment_id"]: modes(way) for way in ways(out)}
    for mode in MODES:
        allowed = EVERYONE & ~modes_of({"mode": [mode]})
        assert got[mode] == (allowed, allowed)
