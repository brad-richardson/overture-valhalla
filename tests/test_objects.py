"""No list, copy, overwrite, rename or delete operation is available to this client."""

import base64
import hashlib
import io
import json
import shutil
from types import SimpleNamespace

import pytest
from conftest import parquet, road
from test_build import ENDS, LINE, ban

from overture_valhalla import loader, manifest
from overture_valhalla.objects import Store


class ClientError(Exception):
    def __init__(self, status):
        self.response = {"ResponseMetadata": {"HTTPStatusCode": status}}


class Client:
    exceptions = SimpleNamespace(ClientError=ClientError)

    def __init__(self):
        self.data = {}
        self.reads = []
        self.failures = []

    def put_object(self, *, Bucket, Key, Body, ChecksumSHA256, IfNoneMatch):
        assert Bucket == "test" and IfNoneMatch == "*"
        raw = Body.read()
        digest = hashlib.sha256(raw)
        assert Key == f"jobs/sha256/{digest.hexdigest()}"
        assert ChecksumSHA256 == base64.b64encode(digest.digest()).decode()
        if self.failures:
            raise ClientError(self.failures.pop())
        if Key in self.data:
            raise ClientError(412)
        self.data[Key] = raw

    def get_object(self, *, Bucket, Key):
        assert Bucket == "test"
        self.reads.append(Key)
        return {"Body": io.BytesIO(self.data[Key])}


@pytest.fixture
def task(project, tmp_path, monkeypatch):
    monkeypatch.setattr(loader, "PART", 1)
    cfg, control = project(
        mine=[
            road("a", LINE, ENDS, prohibited_transitions=[ban(("b", "b"))]),
            road("b", [LINE[-1], (0.003, 0)], [("b", 0.0), ("c", 1.0)]),
        ]
    )
    plan = tmp_path / "plan"
    loader.build(cfg, control, save=plan)
    return Store(Client(), "test", "jobs/"), plan, control


def test_independent_workers_fetch_only_their_own_inputs(task, tmp_path):
    store, plan, control = task
    client = store.client
    (plan / "unrelated.parquet").write_text("unrelated data")
    client.failures.append(409)
    digest, count = store.publish(plan)
    assert count == 2 and digest == manifest.digest(plan / "plan.json")
    assert b"unrelated data" not in client.data.values()
    assert list(client.data)[-1] == store._key(digest)
    shards = [store._key(manifest.digest(plan / f"segments.{i:04}.parquet")) for i in range(count)]
    shutil.rmtree(plan)
    scratch = tmp_path / "part=1" / "area[0]"
    scratch.mkdir(parents=True)
    receipts = []
    for i in (1, 0):
        client.reads.clear()
        receipts.append(store.convert(digest, i, scratch=scratch))
        # Duplicate empty output tables can trigger additional reads after conditional PUT.
        assert client.reads[:2] == [store._key(digest), shards[i]]
        assert shards[1 - i] not in client.reads
        assert not list(scratch.iterdir())
    client.reads.clear()
    out = tmp_path / "assembled"
    assert store.assemble(digest, receipts, out, scratch=scratch)["turn restrictions"] == 1
    assert not set(shards).intersection(client.reads)
    assert not list(scratch.iterdir())
    for path in control.glob("*.parquet"):
        assert parquet(path) == parquet(out / path.name)


def test_interrupted_publication_and_retries(task):
    store, plan, _ = task
    client = store.client
    client.failures.append(403)
    with pytest.raises(ClientError):
        store.publish(plan)
    assert not client.data
    ref = store.publish(plan)
    before = client.data.copy()
    assert ref == store.publish(plan)
    assert before == client.data
    digest, _ = ref
    first = store.convert(digest, 0)
    assert store.convert(digest, 0) == first
    client.data[store._key(digest)] = b"corrupt winner"
    with pytest.raises(ValueError, match="damaged object"):
        store.publish(plan)
    with pytest.raises(ValueError, match="damaged object"):
        store.convert(digest, 1)


def test_receipt_set_and_inventory_are_verified_before_assembly(task, tmp_path):
    store, plan, _ = task
    digest, _ = store.publish(plan)
    receipt = store.convert(digest, 0)
    out = tmp_path / "joined"
    for receipts, error in [
        ([receipt], "missing parts"),
        ([receipt, receipt], "duplicate"),
        ([(1, receipt[1])], "does not match"),
        ([(0, "../escape")], "invalid object digest"),
    ]:
        with pytest.raises(ValueError, match=error):
            store.assemble(digest, receipts, out)
        assert not out.exists()
    client = store.client
    meta = json.loads(client.data[store._key(receipt[1])])
    original = meta["files"].pop("rules.0000.parquet")
    meta["files"][str(tmp_path / "unsafe")] = original
    raw = json.dumps(meta).encode()
    wrong = hashlib.sha256(raw).hexdigest()
    client.data[store._key(wrong)] = raw
    with pytest.raises(ValueError, match="unexpected inventory"):
        store.assemble(digest, [(0, wrong)], out)
    assert not (tmp_path / "unsafe").exists()
    other = store.convert(digest, 1)
    client.data[store._key(original)] = b"damaged result"
    with pytest.raises(ValueError, match="damaged object"):
        store.assemble(digest, [receipt, other], out)
    assert not out.exists()


def test_mixed_checkpoints_and_local_damage(task, tmp_path, project):
    store, plan, _ = task
    digest, _ = store.publish(plan)
    with pytest.raises(ValueError, match="outside plan"):
        store.convert(digest, -1)
    receipt = store.convert(digest, 0)
    cfg, _ = project(mine=[road("other", LINE, ENDS)])
    other = tmp_path / "other"
    loader.build(cfg, other, prepare_only=True)
    second, _ = store.publish(other)
    with pytest.raises(ValueError, match="does not match"):
        store.assemble(second, [receipt], tmp_path / "joined")
    (plan / "nodes.parquet").write_bytes(b"changed")
    with pytest.raises(ValueError, match="invalid local file"):
        store.publish(plan)


def test_missing_or_duplicate_receipts_cost_only_metadata(task, tmp_path):
    store, plan, _ = task
    plan_id, _ = store.publish(plan)
    first = store.convert(plan_id, 0)
    for results in ([first], [first, first]):
        store.client.reads.clear()
        with pytest.raises(ValueError, match="missing parts|duplicate"):
            store.assemble(plan_id, results, tmp_path / "candidate")
        assert store.client.reads == [store._key(plan_id), store._key(first[1])]
