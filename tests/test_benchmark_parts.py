"""Keep benchmark failures visible even if routing only changes attribution or availability."""

import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from overture_valhalla.compare import Made


@pytest.fixture
def bench(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "checks"))
    import benchmark_parts

    return benchmark_parts


def test_native_compares_routes_and_missing_trips(bench, monkeypatch, tmp_path):
    @contextmanager
    def service(name, make, folder):
        (folder / "peak").write_text("123")
        graph = folder / "graph"
        graph.mkdir()
        (graph / "manifest.json").write_text(json.dumps({"tiles": {"rejected_times": []}}))
        yield None

    monkeypatch.setattr(bench, "ROOT", tmp_path)
    monkeypatch.setattr(bench.runtime, "build_image", lambda: None)
    monkeypatch.setattr(bench.runtime, "_service", service)
    monkeypatch.setattr(bench.runtime, "_docker", lambda *args: None)
    trips = {"first": Made(2.0, 1.0, ("a", "b"), ("shape",)), "second": None}
    monkeypatch.setattr(bench.compare, "travel", lambda *args: trips)

    def run():
        return bench.native(tmp_path, "massachusetts")

    original = run()
    assert original["memory"] == 123
    assert original["disk"] >= original["tiles"] > 0
    bench.compare_routes(original, run())
    trips["first"] = trips["first"]._replace(segments=("b", "a"))
    with pytest.raises(ValueError, match="first"):
        bench.compare_routes(original, run())
    missing = run()
    del missing["trips"]["second"]
    with pytest.raises(ValueError, match="second"):
        bench.compare_routes(original, missing)
    with pytest.raises(ValueError, match="rejected"):
        bench.compare_routes(original, {**original, "rejected": ["sunset"]})
    trips.clear()
    with pytest.raises(ValueError, match="No trips"):
        run()
