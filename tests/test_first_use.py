"""What someone meets first: releases that are gone, mistyped points, and the map."""

import io
import json
import urllib.error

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
