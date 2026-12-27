"""Exercise both download paths against a miniature local release."""

import json
from pathlib import Path

import duckdb
import pytest

from overture_valhalla.extract import LAYERS, select
from overture_valhalla.manifest import digest


@pytest.fixture
def bucket(tmp_path, monkeypatch):
    repo = Path(__file__).parents[1]
    for subdir in ("examples", "checks"):
        monkeypatch.syspath_prepend(str(repo / subdir))

    layers = {
        "transportation/type=segment": "'road' subtype",
        "base/type=infrastructure": """'barrier' subtype, 'gate' AS class,
            NULL AS names, NULL AS source_tags""",
        "divisions/type=division_area": "'country' subtype, 'a' division_id",
        "divisions/type=division": """'country' subtype, 'US' country, NULL AS region,
            {'driving_side':'right'} norms""",
    }
    with duckdb.connect() as con:
        con.execute("INSTALL spatial; LOAD spatial")
        for layer, columns in layers.items():
            folder = tmp_path / "test" / f"theme={layer}"
            folder.mkdir(parents=True)
            con.execute(
                f"""COPY (SELECT 'a' id, {columns},
                    ST_MakeEnvelope(-72, 42, -70, 43) geometry,
                    {{'xmin': -72, 'ymin': 42, 'xmax': -70, 'ymax': 43}} bbox)
                    TO ? (FORMAT parquet)""",
                [str(folder / "part.parquet")],
            )
    return str(tmp_path)


def test_example_verifies_complete_and_partial_downloads_offline(bucket, tmp_path, monkeypatch):
    import fetch

    data = tmp_path / "driver's data[1]"
    monkeypatch.setattr(fetch, "DATA", data)
    monkeypatch.setattr(fetch, "BUCKET", bucket)
    monkeypatch.setattr(fetch, "pick", lambda release: "test")
    monkeypatch.setattr("sys.argv", ["fetch", "example", "-72", "42", "-70", "43"])
    fetch.main()
    folder = data / "example"
    note = folder / "selection.json"
    assert json.loads(note.read_text())["files"] == {
        f"{n}.parquet": digest(folder / f"{n}.parquet") for n in LAYERS
    }
    config = data / "example.toml"
    config.write_text("custom")
    points = folder / "points.parquet"
    segments = folder / "segments.parquet"
    points.unlink()
    before = segments.stat().st_mtime_ns
    fetch.main()
    assert points.exists() and segments.stat().st_mtime_ns == before
    assert config.read_text() == "custom"

    monkeypatch.setattr(fetch, "pick", lambda *_: pytest.fail("unexpected catalog request"))
    fetch.main()
    original = segments.read_bytes()
    segments.write_bytes(original[:-1] + b"!")
    with pytest.raises(SystemExit, match="segments.parquet"):
        fetch.main()
    points.unlink()
    with pytest.raises(SystemExit, match="segments.parquet"):
        fetch.main()
    assert not points.exists()


def test_regional_and_explicit_extract_reuse_verify_the_same_layers(bucket, tmp_path, monkeypatch):
    import connectors
    import release

    monkeypatch.setattr(release, "WORK", tmp_path / "check")
    monkeypatch.setattr(release, "BUCKET", bucket)
    monkeypatch.setattr(release, "pick", lambda *_: "test")
    folder = release.fetch("test", "boston")
    monkeypatch.setattr(release, "pick", lambda *_: pytest.fail("unexpected catalog request"))
    assert release.fetch("test", "boston") == folder
    assert not select(folder, None, box=release.regions()["boston"]["bbox"])
    with pytest.raises(SystemExit, match="selection.json"):
        select(folder, None, box=release.regions()["london"]["bbox"])

    (folder / "points.parquet").write_bytes(b"broken")
    with pytest.raises(SystemExit, match="points.parquet"):
        release.fetch("test", "boston")
    monkeypatch.setattr(
        "sys.argv", ["connectors", "--extract", str(folder), "--out", str(tmp_path / "new")]
    )
    with pytest.raises(SystemExit, match="points.parquet"):
        connectors.main()
    (folder / "points.parquet").unlink()
    with pytest.raises(SystemExit, match="Missing points"):
        connectors.main()


def test_old_selection_cannot_attest_to_existing_files(tmp_path):
    note = tmp_path / "selection.json"
    old = json.dumps({"format": 1, "release": "first", "box": None, "country": "LU"})
    note.write_text(old)
    (tmp_path / "segments.parquet").touch()
    with pytest.raises(SystemExit, match="Move"):
        select(tmp_path, "first", country="LU")
    assert note.read_text() == old
