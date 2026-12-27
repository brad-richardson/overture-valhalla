"""Optional wheel integration. CI runs these tests with a prebuilt wheel and no Rust."""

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
    pytest.importorskip("ov_worker")
    return rust.Rust.installed()


def test_missing_worker_never_falls_back(project, monkeypatch, capsys):
    cfg, out = project(mine=[road("1", LINE, ENDS)])
    monkeypatch.setitem(sys.modules, "ov_worker", None)
    monkeypatch.setattr(
        sys, "argv", ["ov", "build", str(cfg), "--out", str(out), "--worker", "rust"]
    )
    assert cli.main() == 1
    assert "install ov-worker" in capsys.readouterr().err
    assert not out.exists()
    with pytest.raises(loader.SchemaError, match="unknown worker"):
        loader.build(cfg, out, worker="typo")
    assert loader.build(cfg, out)["ways"] == 1


def test_build_resume_and_mixed_retries(native, project, tmp_path, monkeypatch):
    cfg, out = project(mine=interchange(), side="left", options="alternate_names = true")
    plan, cache = tmp_path / "plan", tmp_path / "cache"
    monkeypatch.setattr(loader, "PART", 1)
    monkeypatch.setattr(loader, "cores", lambda: 2)

    def call(*args):
        monkeypatch.setattr(sys, "argv", ["ov", *map(str, args), "--worker", "rust"])
        assert cli.main() == 0

    call("build", cfg, "--out", out, "--checkpoint", plan)
    expected = json.loads((out / "manifest.json").read_text())
    assert expected["workers"] == [native.producer]
    assert native.producer["version"] == f"{rust.VERSION}+{manifest.digest(native.path)}"
    assert expected["coverage"]["counts"]["turn restrictions"] == 1
    control, direct, mixed = (tmp_path / name for name in ["control", "direct", "mixed"])
    loader.resume(plan, control)
    loader.resume(plan, direct, worker="rust")

    # Keep the Python receipt on retries and fill only missing parts in Rust.
    python = loader.convert_part(plan, 0, cache)
    call("convert-part", plan, 0, "--parts", cache)
    assert checkpoint.read_part(cache / "0000", checkpoint.read(plan), 0) == python
    with ThreadPoolExecutor(2) as pool:
        convert = partial(loader.convert_part, plan, cache=cache, worker="rust")
        one, two = pool.map(convert, [3, 3])
    assert one == two
    assert one["producer"] == native.producer
    call("resume", plan, "--parts", cache, "--out", mixed)
    for other in [control, direct, mixed]:
        actual = json.loads((other / "manifest.json").read_text())
        if other == mixed:
            assert actual["workers"] == [python["producer"], native.producer]
        assert actual["coverage"] == expected["coverage"]
        assert actual["files"].keys() == expected["files"].keys()
        for file in actual["files"]:
            assert parquet(out / file) == parquet(other / file), file

    (cache / "0003/ways.0003.parquet").write_bytes(b"damaged")
    with pytest.raises(loader.SchemaError, match="damaged"):
        convert(3)


@pytest.mark.parametrize("prefix", ["", "1"])
def test_unicode_route_numbers_follow_running_python(native, project, tmp_path, prefix):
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
    plan = tmp_path / "plan"
    loader.build(cfg, out, save=plan)
    other = tmp_path / "other"
    loader.resume(plan, other, worker="rust")
    ways = parquet(out / "ways.0000.parquet")
    assert len(ways) == (2 if "\U00011f52".isdecimal() else 1)
    assert ways == parquet(other / "ways.0000.parquet")


def test_reject_stale_package_and_binary(native, project, tmp_path, monkeypatch):
    cfg, out = project(mine=[road("1", LINE, ENDS)])
    plan, cache = tmp_path / "plan", tmp_path / "cache"
    loader.build(cfg, plan, prepare_only=True)
    with monkeypatch.context() as m:
        m.setattr(rust, "version", lambda _: "0.0.1")
        with pytest.raises(loader.SchemaError, match="expected ov-worker"):
            loader.resume(plan, out, worker="rust")
    with monkeypatch.context() as m:
        m.setattr(rust.records, "ROUTING_RULES", 999)
        with pytest.raises(loader.SchemaError, match="incompatible worker protocol"):
            loader.build(cfg, out, worker="rust")
        assert not out.exists()

    def stale(*args, **kwargs):
        return SimpleNamespace(returncode=0, stdout=b'{"protocol": -1}')

    monkeypatch.setattr(rust.subprocess, "run", stale)
    with pytest.raises(loader.SchemaError, match="incompatible ov-worker"):
        loader.convert_part(plan, 0, cache, worker="rust")
    assert not list(cache.iterdir())


def test_wrong_way_count_stops_publication(native, project, tmp_path, monkeypatch):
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
        loader.build(cfg, out, worker="rust")
    assert not out.exists()
    with pytest.raises(loader.SchemaError, match="incompatible way IDs"):
        loader.convert_part(plan, 0, cache, worker="rust")
    assert not list(cache.iterdir())


@pytest.mark.parametrize(
    "dimension,unit,value",
    [
        ("height", "m", 1e24),
        ("height", "m", float("inf")),
        ("weight", "t", 9e16),  # fits in tonnes, overflows after conversion to short tons
    ],
)
def test_reject_vehicle_limit_overflow(
    native, project, tmp_path, monkeypatch, dimension, unit, value
):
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
        loader.convert_part(plan, 0, cache, worker="rust")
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
    remote = [store.convert(plan_id, i, worker="rust") for i in range(count)]
    # An independent scheduler can select a Python retry and keep the Rust results.
    remote[0] = store.convert(plan_id, 0)
    other = Local(local.plan, tmp_path / "independent")
    assert other.convert(plan_id, 1, worker="rust") == remote[1]
    assert other.convert(plan_id, 1) == remote[1]

    # The resolver and writer run without the conversion wheel.
    monkeypatch.setitem(sys.modules, "ov_worker", None)
    store.materialize(store.resolve(plan_id, reversed(remote)), out)
    expected, actual = [json.loads((f / "manifest.json").read_text()) for f in (control, out)]
    assert actual["workers"] == [*expected["workers"], native.producer]
    assert actual["coverage"] == expected["coverage"]
    assert actual["files"].keys() == expected["files"].keys()
    for name in actual["files"]:
        assert parquet(out / name) == parquet(control / name), name
