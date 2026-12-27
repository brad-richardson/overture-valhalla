"""The offline tests exercise the meter without requiring RustFS or boto3."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from conftest import road
from test_build import ENDS, LINE
from test_objects import Client

from overture_valhalla import loader
from overture_valhalla.pipeline import Store


@pytest.fixture
def check(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "checks"))
    import benchmark_objects

    return benchmark_objects


def test_trial_counts_retries_separately(check, project, tmp_path):
    class SizedClient(Client):
        def get_object(self, *, Bucket, Key):
            return super().get_object(Bucket=Bucket, Key=Key) | {
                "ContentLength": len(self.data[Key])
            }

    config, _ = project(mine=[road("a", LINE, ENDS)])
    plan = tmp_path / "plan"
    loader.build(config, plan, prepare_only=True)
    meter = check.Meter(SizedClient())
    result = check.measure(plan, Store(meter, "test", "jobs"), tmp_path)
    assert result["scratch_empty"] and result["matching_tables"] > 0
    assert meter.created == {k: len(v) for k, v in meter.client.data.items()}
    first, repeat = meter.stages["publish"], meter.stages["republish"]
    assert repeat.get("puts", 0) == 0
    assert first["puts"] == repeat["duplicates"] == repeat["gets"]
    assert first["put_bytes"] == repeat["duplicate_object_bytes"] == repeat["get_bytes"]


def test_cleanup_refuses_extra_objects(check):
    client = Mock()
    client.get_paginator.return_value.paginate.return_value = [
        {"Contents": [{"Key": "trial/a", "Size": 10}]},
        {"Contents": [{"Key": "extra", "Size": 1}]},
    ]
    with pytest.raises(ValueError, match="unexpected inventory"):
        check.clean(client, "trial-bucket", {"trial/a": 10})
    client.delete_objects.assert_not_called()
    client.delete_bucket.assert_not_called()
