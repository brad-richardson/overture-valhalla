"""What someone meets first: releases that are gone, mistyped points, and the map."""

import io
import json
import subprocess
import urllib.error
from pathlib import Path

import pytest

from overture_valhalla import cli, lookup, releases


def reply(code: int, text: str):
    def urlopen(req, timeout):
        body = json.dumps({"error_code": code, "error": text}).encode()
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(body))

    return urlopen


def test_a_release_that_is_gone_names_those_online(monkeypatch):
    monkeypatch.setattr(releases, "online", lambda: ["2026-11-18.0", "2026-12-16.0"])
    assert releases.pick() == "2026-12-16.0"
    assert releases.pick("2026-11-18.0") == "2026-11-18.0"
    with pytest.raises(releases.NotOnline, match=r"2026-11-18\.0, 2026-12-16\.0"):
        releases.pick("2026-10-21.0")


@pytest.mark.parametrize(
    ("code", "error", "hint"),
    [(171, lookup.NoRoute, "longitude first"), (125, lookup.ValhallaError, "Use auto, truck")],
)
def test_common_mistakes_get_a_hint(monkeypatch, code, error, hint):
    monkeypatch.setattr(lookup.urllib.request, "urlopen", reply(code, "what Valhalla said"))
    with pytest.raises(error, match=f"what Valhalla said.*{hint}"):
        lookup.http("http://127.0.0.1:1")("route", {})


def test_the_map_has_the_route_and_no_way_out_of_the_script(monkeypatch, tmp_path):
    # Two points at (2, 1) and (2.00001, 1.00001) in Valhalla's encoding, 6 decimal places.
    leg = {"shape": "_c`|@_gayB" + "SS", "summary": {"length": 1, "time": 60},
           "maneuvers": [{"length": 1, "instruction": "Onto </script> Street", "begin_shape_index": 1}]}  # fmt: skip
    found = {"trip": {"legs": [leg], "summary": leg["summary"]}, "segments": []}
    monkeypatch.setattr(cli, "route", lambda *a: found)
    page = tmp_path / "route.html"
    monkeypatch.setattr("sys.argv", ["x", "route", "2", "1", "2.1", "1", "--map", str(page)])
    assert cli.main() == 0
    line, turn = lookup.geojson(found)["features"]
    assert line["geometry"]["coordinates"] == [(2.0, 1.0), (2.00001, 1.00001)]
    assert turn["geometry"]["coordinates"] == (2.00001, 1.00001)
    text = page.read_text()
    assert "Onto \\u003c/script> Street" in text and "ROUTE" not in text
    # The credit is always in view, with a link to the license of the data.
    credit = text.split("customAttribution")[1].split("`")[1]
    assert 'href="https://www.openstreetmap.org/copyright">OpenStreetMap' in credit
    assert "Overture Maps Foundation" in credit and "compact: false" in text


@pytest.mark.parametrize("admin", ["", "/tiles/admin.sqlite"])
@pytest.mark.parametrize("zones", ["", "/tiles/timezones.sqlite"])
def test_the_license_file_names_only_the_sources_that_were_used(admin, zones):
    script = Path(__file__).parent.parent / "docker/write_license.sh"
    text = subprocess.run(["bash", script, admin, zones], check=True, capture_output=True, text=True).stdout  # fmt: skip
    assert "(c) OpenStreetMap contributors, Overture Maps Foundation" in text
    assert "https://opendatacommons.org/licenses/odbl/1-0/" in text
    assert "https://www.openstreetmap.org/copyright" in text
    assert "has its own license" in text
    assert ("geoBoundaries" in text and "CC BY 4.0" in text) == bool(admin)
    assert ("timezone-boundary-builder" in text) == bool(zones)


@pytest.mark.parametrize("contents", [None, "driving_side = "])
def test_missing_or_invalid_config_names_the_file(monkeypatch, tmp_path, capsys, contents):
    path = tmp_path / "roads.toml"
    if contents is not None:
        path.write_text(contents)
    monkeypatch.setattr("sys.argv", ["overture-valhalla", "build", str(path)])
    assert cli.main() == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert str(path) in captured.err and captured.err.startswith("error: ")
    assert "Traceback" not in captured.err


def test_extract_cache_pins_area_and_release_before_any_layer(tmp_path):
    from overture_valhalla.extract import select

    box = [0, 1, 2, 3]
    select(tmp_path, "first", box=box)
    assert "segments" in select(tmp_path, "first", box=box)
    (tmp_path / "segments.parquet").touch()
    with pytest.raises(SystemExit, match="segments.parquet"):
        select(tmp_path, "first", box=box)
    for release, area in [
        ("first", {"box": [0, 1, 2, 4]}),
        ("first", {"country": "LU"}),
        ("next", {"box": box}),
    ]:
        with pytest.raises(SystemExit, match="selection.json"):
            select(tmp_path, release, **area)


def test_legacy_extract_with_unknown_bounds_is_left_alone(tmp_path):
    from overture_valhalla.extract import select

    old = tmp_path / "points.parquet"
    old.write_bytes(b"old")
    with pytest.raises(SystemExit, match="Move"):
        select(tmp_path, "first", box=[0, 1, 2, 3])
    assert old.read_bytes() == b"old"
    assert not (tmp_path / "selection.json").exists()
