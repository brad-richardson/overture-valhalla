"""Only the writer host should need to fetch road geometry."""

import hashlib
import json
import shutil

import pytest
from conftest import deny, parquet, road
from test_boundaries import check_routes, interchange
from test_objects import Client

from overture_valhalla import loader
from overture_valhalla.pipeline import Store


def publish(store, config):
    plan_id, parts = store.prepare(config)
    receipts = [store.convert(plan_id, i) for i in reversed(range(parts))]
    if parts:
        assert store.convert(plan_id, 0) == receipts[-1]
    return plan_id, receipts


def test_resolution_fetches_disjoint_tables_and_matches_local(project, tmp_path, monkeypatch):
    config, control = project(mine=interchange())
    monkeypatch.setattr(loader, "PART", 1)
    monkeypatch.setattr(loader, "_run", lambda job, pending: list(map(job, pending)))
    loader.build(config, control)
    client = Client()
    store = Store(client, "test", "jobs")
    plan_id, receipts = publish(store, config)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    fetched = []
    original = Store._fetch

    def record(self, folder, meta, name):
        fetched.append(name)
        original(self, folder, meta, name)

    monkeypatch.setattr(Store, "_fetch", record)
    ref = store.resolve(plan_id, iter(receipts), scratch=scratch)
    assert not list(scratch.iterdir())
    assert sorted(fetched) == sorted(
        ["nodes.parquet"]
        + [f"{t}.{i:04}.parquet" for i in range(4) for t in ("pieces", "branches", "rules")]
    )
    resolution = json.loads(client.data[store._key(ref)])
    assert resolution["receipts"] == [d for _, d in reversed(receipts)]
    assert set(resolution["files"]) == {
        "signs.0004.parquet",
        "restrictions.0004.parquet",
        "skipped.0004.parquet",
    }
    assert store.resolve(plan_id, reversed(receipts)) == ref
    # A new client and only the resolution ID are enough on the writer host.
    fetched.clear()
    writer = Store(client, "test", "jobs")
    monkeypatch.setattr(loader, "connect", lambda *_: pytest.fail("resolved twice"))
    out = tmp_path / "remote"
    result = writer.materialize(ref, out, scratch=scratch)
    assert not list(scratch.iterdir())
    assert sorted(fetched) == sorted(
        ["rail.parquet", *resolution["files"]]
        + [
            f"{t}.{i:04}.parquet"
            for i in range(4)
            for t in ("ways", "waynodes", "points", "access", "speeds", "skipped")
        ]
    )
    assert result["turn restrictions"] == result["signs"] == 1
    actual, expected = [json.loads((p / "manifest.json").read_text()) for p in (out, control)]
    for field in ("coverage", "workers", "sources", "options"):
        assert actual[field] == expected[field]
    assert actual["files"].keys() == expected["files"].keys()
    for name in actual["files"]:
        assert parquet(out / name) == parquet(control / name)


def test_zero_part_resolution(project, tmp_path):
    config, out = project(mine=[road("r", [(0, 0), (0.01, 0)], [], subtype="rail", cls="subway")])
    store = Store(Client(), "test", "jobs")
    plan_id, receipts = publish(store, config)
    assert not receipts
    ref = store.resolve(plan_id, receipts)
    result = store.materialize(ref, out, export_map=False)
    assert result["skipped"] == [("rail segment", 1)]
    assert result["signs"] == result["turn restrictions"] == 0
    assert not (out / "way_map.parquet").exists()


def test_resolution_checks_objects_at_both_ends(project, tmp_path):
    config, out = project(mine=interchange())
    client = Client()
    store = Store(client, "test", "jobs")
    plan_id, receipts = publish(store, config)
    meta = json.loads(client.data[store._key(receipts[0][1])])
    broken = store._key(meta["files"]["pieces.0000.parquet"])
    saved = client.data[broken]
    client.data[broken] = b"corrupt"
    with pytest.raises(ValueError, match="damaged object"):
        store.resolve(plan_id, receipts)
    client.data[broken] = saved
    ref = store.resolve(plan_id, receipts)
    resolution = json.loads(client.data[store._key(ref)])
    for name, data in [("signs.0001.parquet", resolution), ("waynodes.0000.parquet", meta)]:
        broken = store._key(data["files"][name])
        saved = client.data[broken]
        client.data[broken] = b"corrupt"
        with pytest.raises(ValueError, match="damaged object"):
            store.materialize(ref, out)
        assert not out.exists()
        client.data[broken] = saved
    resolution["files"]["../extra"] = resolution["files"].pop("signs.0001.parquet")
    raw = json.dumps(resolution).encode()
    wrong = hashlib.sha256(raw).hexdigest()
    client.data[store._key(wrong)] = raw
    with pytest.raises(ValueError, match="resolution inventory"):
        store.materialize(wrong, out)
    assert not out.exists()


@pytest.mark.docker
@pytest.mark.skipif(not shutil.which("docker"), reason="needs docker")
@pytest.mark.parametrize("worker", ["python", "rust"])
def test_writer_matches_local_after_cross_tile_retries(
    project, image, tmp_path, monkeypatch, worker
):
    if worker == "rust":
        pytest.importorskip("ov_worker")

    clock = road(
        "clock",
        [(10.03, 1.02), (10.04, 1.02)],
        [("x", 0), ("y", 1)],
        access_restrictions=[deny(during="sunset")],
    )
    config, local = project(mine=[*interchange(), clock])
    monkeypatch.setattr(loader, "PART", 1)
    monkeypatch.setattr(loader, "_run", lambda job, pending: list(map(job, pending)))
    loader.build(config, local)
    store = Store(Client(), "test", "jobs")
    plan_id, count = store.prepare(config)
    assert count == 5
    first = [store.convert(plan_id, i, worker=worker) for i in range(count)]
    retried = [store.convert(plan_id, i, worker=worker) for i in reversed(range(count))]
    assert first == retried[::-1]
    ref = store.resolve(plan_id, retried)
    remote = tmp_path / "writer"
    store.materialize(ref, remote, export_map=False)

    def inspect(folder):
        tiles = tmp_path / f"{folder.name}-tiles"
        routes = check_routes(folder, tiles=tiles)
        manifest = json.loads((tiles / "graph" / "manifest.json").read_text())
        (rejection,) = manifest["tiles"]["rejected_times"]
        assert rejection["segment_id"] == "clock"
        return routes, rejection

    assert inspect(local) == inspect(remote)
