"""A scheduler can run the same three stages on shared files and object storage."""

import json

import pytest
from conftest import parquet, road
from test_boundaries import interchange
from test_build import ENDS, LINE
from test_objects import Client

from overture_valhalla import loader, lookup
from overture_valhalla.pipeline import Local, Store


@pytest.fixture(params=["local", "objects"])
def backend(request, tmp_path):
    if request.param == "local":
        return Local(tmp_path / "plan", tmp_path / "parts")
    return Store(Client(), "test", "jobs")


def test_stages_match_a_local_build(backend, project, tmp_path, monkeypatch):
    # Shared connectors, a signed ramp and a truck restriction cross part boundaries.
    config, control = project(roads=interchange())
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(loader, "PART", 1)
    monkeypatch.setattr(loader, "_run", lambda job, pending: list(map(job, pending)))
    loader.build(config, control, export_map=False)
    plan_id, count = backend.prepare(config, scratch=scratch)
    assert count == 4
    config.unlink()
    receipts = [backend.convert(plan_id, i, scratch=scratch) for i in reversed(range(count))]
    assert backend.convert(plan_id, 1, scratch=scratch) == receipts[2]
    # Transport the references as JSON, then discard even the worker inputs locally.
    receipts = json.loads(json.dumps(receipts))
    if isinstance(backend, Local):
        for shard in backend.plan.glob("segments.*.parquet"):
            shard.unlink()
    monkeypatch.setattr(loader, "_convert", lambda *_: pytest.fail("unexpected conversion"))
    out = tmp_path / "candidate"
    with pytest.raises(ValueError, match="missing parts"):
        backend.assemble(plan_id, receipts[1:], out, scratch=scratch)
    assert not out.exists()
    summary = backend.assemble(plan_id, iter(receipts), out, scratch=scratch, export_map=False)
    assert summary["turn restrictions"] == summary["signs"] == 1
    assert not list(scratch.iterdir())
    assert not (out / "way_map.parquet").exists()
    actual, expected = [json.loads((p / "manifest.json").read_text()) for p in (out, control)]
    for field in ("coverage", "workers", "sources", "options"):
        assert actual[field] == expected[field]
    assert actual["files"].keys() == expected["files"].keys()
    for name in actual["files"]:
        assert parquet(out / name) == parquet(control / name)
    with lookup.open_map(out) as mapping:
        assert mapping.read({1}, details=False)


def test_strict_assembly_never_fills_a_gap(backend, project, tmp_path):
    config, out = project(roads=[road("a", LINE, ENDS)])
    plan_id, count = backend.prepare(config)
    assert count == 1
    for bad in (True, -1, count):
        with pytest.raises(ValueError, match="outside plan"):
            backend.convert(plan_id, bad)
    with pytest.raises(ValueError, match="missing parts"):
        backend.assemble(plan_id, [], out)
    result = backend.convert(plan_id, 0)
    for receipts in ([result, result], [(False, result[1])], [(0, None)]):
        with pytest.raises(ValueError):
            backend.assemble(plan_id, receipts, out)
        assert not out.exists()
    backend.assemble(plan_id, [result], out)
    assert (out / "way_map.parquet").exists()
    with pytest.raises(ValueError, match="new output"):
        backend.assemble(plan_id, [result], out)


def test_local_task_and_receipt_are_bound_to_the_requested_plan(project, tmp_path):
    config, out = project(roads=[road("a", LINE, ENDS)])
    local = Local(tmp_path / "plan", tmp_path / "cache")
    plan_id, _ = local.prepare(config)
    for wrong in (None, "0" * 64):
        with pytest.raises(ValueError, match="plan ID"):
            local.convert(wrong, 0)
        with pytest.raises(ValueError, match="plan ID"):
            local.assemble(wrong, [], out)
    assert not local.parts.exists()
    receipt = local.convert(plan_id, 0)
    with pytest.raises(ValueError, match="receipt does not match"):
        local.assemble(plan_id, [(0, plan_id)], out)
    (local.parts / "0000" / "ways.0000.parquet").write_bytes(b"damaged")
    with pytest.raises(ValueError, match="damaged checkpoint"):
        local.assemble(plan_id, [receipt], out)
    assert not out.exists()


def test_no_road_parts(backend, project):
    config, out = project(roads=[road("r", LINE, [], subtype="rail", cls="subway")])
    plan_id, count = backend.prepare(config)
    assert count == 0
    summary = backend.assemble(plan_id, [], out)
    assert summary["skipped"] == [("rail segment", 1)]
    assert not parquet(out / "way_map.parquet")


def test_remote_files_land_directly_in_private_output_staging(project, tmp_path, monkeypatch):
    config, out = project(roads=[road("a", LINE, ENDS)])
    store = Store(Client(), "test", "jobs")
    plan_id, _ = store.prepare(config)
    receipt = store.convert(plan_id, 0)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    fetch = store._fetch
    seen = []

    def check(folder, meta, name):
        if "part" in meta:
            assert folder.parent.parent == out.parent
            assert not out.exists()
            assert not folder.is_relative_to(scratch)
            seen.append(name)
        fetch(folder, meta, name)

    monkeypatch.setattr(store, "_fetch", check)
    store.assemble(plan_id, [receipt], out, scratch=scratch)
    assert len(seen) == len(set(seen)) == 10
    assert "waynodes.0000.parquet" in seen
    assert "inferences.0000.parquet" in seen


def test_reject_scratch_inside_local_parts(project, tmp_path):
    config, _ = project(roads=[road("a", LINE, ENDS)])
    local = Local(tmp_path / "plan", tmp_path / "parts")
    with pytest.raises(ValueError, match="scratch space outside"):
        local.prepare(config, scratch=local.parts / "0000")
    assert not local.parts.exists()
