"""Exercise an installed wheel from both Python and a shell on the same plan."""

import json
import subprocess

import ov_worker
import pytest
from benchmark import check
from conftest import parquet, point, road
from test_boundaries import interchange
from test_build import limit

from overture_valhalla import checkpoint, loader, manifest

pytest_plugins = ("conftest",)


def test_boundary_roundtrip(project, tmp_path, monkeypatch):
    # The middle coordinate repeats. Both speed changes lie within one metre of a vertex.
    routes = [
        {"network": "US:US", "ref": ref, "between": None}
        for ref in ["10", "２", "٠٣", "¹", "Ⅳ", "099999999999999999999999"]
    ]
    extra = road(
        "unicode",
        [(11, 0), (11.005, 0), (11.005, 0), (11.010, 0)],
        [("u", 0.0), ("v", 0.500001), ("w", 1.0)],
        routes=routes,
        speed_limits=[limit(50, between=[0.0, 0.499999]), limit(60, between=[0.500002, 1.0])],
    )
    cfg, out = project(mine=[*interchange(), extra])
    plan, py, rs = (tmp_path / key for key in ("plan", "python", "rust"))
    monkeypatch.setattr(loader, "PART", 1)
    monkeypatch.setattr(loader, "cores", lambda: 2)
    assert loader.build(cfg, plan, prepare_only=True)["parts"] == 5
    meta = checkpoint.read(plan)
    for i in reversed(range(meta["parts"])):
        loader.convert_part(plan, i, py)
        if i % 2:
            subprocess.run(["ov-worker", plan, str(i), rs], check=True)
        else:
            ov_worker.convert_part(plan, i, rs)
        actual = rs / f"{i:04}"
        checkpoint.read_part(actual, meta, i)
        assert check(py / actual.name, actual)
    baseline = tmp_path / "baseline"
    loader.resume(plan, baseline, cache=py)
    loader.resume(plan, out, cache=rs)
    assert check(baseline, out, assembled=True)
    (producer,) = json.loads((out / "manifest.json").read_text())["workers"]
    assert producer["name"] == "rust"
    assert producer["version"].endswith(manifest.digest(ov_worker.executable()))
    assert parquet(out / "restrictions.*.parquet")
    assert parquet(out / "signs.*.parquet")
    refs = [
        row["ref"]
        for path in out.glob("ways.*.parquet")
        for row in parquet(path)
        if row["segment_id"] == "unicode"
    ]
    assert refs == ["US ２;US ٠٣;US 10;US ¹;US 099999999999999999999999;Ⅳ"] * 2


@pytest.mark.parametrize("damage", ["format", "routing_rules", "marker", "shard", "part"])
def test_invalid_input(project, tmp_path, damage):
    cfg, plan = project(mine=interchange())
    loader.build(cfg, plan, prepare_only=True)
    if damage == "shard":
        (plan / checkpoint.shard(0)).write_bytes(b"")
    elif damage == "marker":
        (plan / "complete").write_text("")
    elif damage in ("format", "routing_rules"):
        data = json.loads((plan / "plan.json").read_text())
        data[damage] += 1
        checkpoint._seal(plan, data)
    cache = tmp_path / "cache"
    with pytest.raises(subprocess.CalledProcessError):
        ov_worker.convert_part(plan, 100 if damage == "part" else 0, cache)
    assert not cache.exists()


def test_null_control_tag_is_distinct_from_absent(project, tmp_path):
    line = road("r", [(0, 0), (0.001, 0), (0.002, 0), (0.003, 0)], [("u", 0), ("v", 1)])
    cfg, _ = project(
        roads=[line],
        controls=[
            point("stop", (0.001, 0), direction="90", stop=None),
            point("stop", (0.002, 0), direction="90"),
        ],
    )
    plan, py, rs = (tmp_path / key for key in ("plan", "python", "rust"))
    loader.build(cfg, plan, prepare_only=True)
    loader.convert_part(plan, 0, py)
    ov_worker.convert_part(plan, 0, rs)
    assert check(py / "0000", rs / "0000")
    (control,) = parquet(rs / "0000" / "points.0000.parquet")
    assert control["control"] == 2
