"""Guard the boundary between irrelevant tile churn and real changes in the graph."""

import struct
from contextlib import contextmanager
from pathlib import Path

import pytest


@pytest.fixture
def check(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "checks"))
    import benchmark_tiles

    monkeypatch.setattr(benchmark_tiles.runtime, "VERSION", "3.9.3")
    return benchmark_tiles


def record(*, timed=False, mins=0, via=3, probability=0, modes=1):
    word = (1 << 16) | (modes << 4) | (mins << 28) | (probability << 40)
    return struct.pack("<QQQQ", 1 | (int(timed) << 46), 2, word, via)


def tile(*records, reverse=b"", checksum=0, dataset=123):
    header = bytearray(272)
    struct.pack_into("<Q", header, 32, dataset)
    forward = b"".join(records)
    start = len(header) + len(forward)
    struct.pack_into("<QIII", header, 88, checksum, len(header), start, start + len(reverse))
    return bytes(header) + forward + reverse + b"edge info"


def test_only_ignore_unused_restriction_fields(check):
    a, b = record(), record(mins=5)
    assert check.classify(tile(a), tile(a)) == "identical"
    assert check.classify(tile(a), tile(a, checksum=1 << 48)) == "tileset ID"
    assert check.classify(tile(a), tile(a, checksum=1)) == "checksum"
    assert check.classify(tile(a), tile(b, checksum=123)) == "unused bits"
    assert check.classify(tile(reverse=a), tile(reverse=b)) == "unused bits"
    assert check.classify(tile(a), tile(a, dataset=124)) == "other"
    assert check.classify(tile(a), tile(b)[:-1] + b"x") == "other"
    assert check.classify(tile(record(timed=True)), tile(record(timed=True, mins=5))) == "other"
    for changed in (record(timed=True), record(modes=2), record(probability=55), record(via=8)):
        assert check.classify(tile(a), tile(changed)) == "other"
        assert check.classify(tile(a, changed), tile(changed, a)) == "restriction order"
        assert check.classify(tile(a, a, changed), tile(a, changed, changed)) == "other"
        assert check.classify(tile(a, reverse=changed), tile(changed, reverse=a)) == "other"


def test_different_layout_or_broken_via_count(check, monkeypatch):
    with pytest.raises(ValueError, match="length"):
        check.classify(tile(record()), tile(record()[:16] + struct.pack("<Q", 5 << 16) + bytes(8)))
    monkeypatch.setattr(check.runtime, "VERSION", "future")
    assert check.classify(tile(record()), tile(record(mins=1))) == "other"


@pytest.mark.parametrize(
    "strict, change, expected",
    [
        (False, "unused", 0),
        (True, "unused", 1),
        (False, "trip", 1),
        (False, "missing", 1),
        (False, "graph", 1),
    ],
)
def test_replay_checks_every_trip_and_tile(check, monkeypatch, tmp_path, strict, change, expected):
    @contextmanager
    def serve(built, *, threads, tiles):
        graph = tiles / "graph"
        graph.mkdir(parents=True)
        if threads == 1 or change != "missing":
            via = 8 if threads == 4 and change == "graph" else 3
            (graph / "a.gph").write_bytes(tile(record(mins=threads, via=via)))
        yield threads

    monkeypatch.setattr(check.runtime, "build_image", lambda: None)
    monkeypatch.setattr(check.runtime, "serve", serve)
    monkeypatch.setattr(check.lookup, "map_id", lambda path: 123)
    monkeypatch.setattr(
        check.compare,
        "trace_trips",
        lambda n, trips, path: {"a": n if change == "trip" else 0, "b": None},
    )
    assert check.benchmark(tmp_path, ["a", "b"], [1, 4], strict) == expected


def test_cannot_overwrite_an_existing_tile_directory(check, tmp_path, monkeypatch):
    monkeypatch.setattr(check.runtime, "_docker", lambda *args: pytest.fail("unexpected build"))
    with pytest.raises(FileExistsError), check.runtime.serve(tmp_path, tiles=tmp_path):
        pytest.fail("unexpected route")
