import json
import shutil
from pathlib import Path

import pytest

from overture_valhalla import cli, demo, validation
from overture_valhalla.compare import Change, Trip, read_trips, trace_trips
from overture_valhalla.loader import SchemaError
from overture_valhalla.lookup import NoRoute

TRIPS = Path(__file__).parents[1] / "examples/closure-trips.csv"
HEADER = "id,mode,from_lon,from_lat,to_lon,to_lat,depart\n"


@pytest.mark.parametrize(
    "rows",
    [
        "",
        "a,auto,0,0,1,2,\na,truck,1,0,1,1,",
        "a,auto,nan,0,1,1,",
        "a,auto,0,0,1,91,",
        "a,walk,1,2,3,4,",
        ",auto,1,2,3,4,",
        "short,auto,2",
        "a,auto,1,2,3,4,2026-02-30T14:00",
        "a,auto,1,2,3,4,2026-07-05T08:00Z",
    ],
)
def test_invalid_trips_fail_before_build(tmp_path, rows):
    path = tmp_path / "trips.csv"
    path.write_text(HEADER + rows)
    with pytest.raises(SchemaError):
        read_trips(path)


def test_departure_and_no_route(tmp_path):
    path = tmp_path / "trips.csv"
    path.write_text(HEADER + "rush,auto,0,0,1,2,2026-08-31T08:00")
    trips = read_trips(path)
    assert trips == [Trip("rush", "auto", (0, 0), (1, 2), "2026-08-31T08:00")]

    def call(action, body):
        assert body["date_time"] == {"type": 1, "value": "2026-08-31T08:00"}
        raise NoRoute()

    assert trace_trips(call, trips) == {"rush": None}
    row = validation.result(Change(trips[0], None, None))
    assert row["kind"] == "neither"
    assert row["shape_changed"] is row["before"] is row["after"] is None


def test_cli_rejects_missing_id_or_output_collision(monkeypatch, tmp_path):
    args = ["ov", "compare", "before", "after", str(TRIPS), "--out", str(tmp_path)]
    for extra in ([], ["--trip", "none"]):
        monkeypatch.setattr("sys.argv", args + extra)
        assert cli.main() == 2


@pytest.mark.docker
@pytest.mark.skipif(not shutil.which("docker"), reason="needs docker")
def test_compare_demo(monkeypatch, tmp_path, image):
    demo._inputs(tmp_path)
    out = tmp_path / "driver's report"
    monkeypatch.setattr(validation, "build_image", lambda: image)
    args = [
        "ov",
        "compare",
        str(tmp_path / "before.toml"),
        str(tmp_path / "after.toml"),
        str(TRIPS),
        "--out",
        str(out),
    ]
    monkeypatch.setattr("sys.argv", args)
    assert cli.main() == 1
    data = json.loads((out / "report.json").read_text())
    area = data["areas"]["local"]
    drive, walk = area["trips"]
    assert drive["kind"] == "slower" and drive["distance_changed"] and drive["shape_changed"]
    assert drive["before"]["start"] == drive["start"] == list(demo.START)
    assert drive["before"]["end_offset_m"] == 0
    assert drive["after"]["segments"] == ["south", "east", "north"]
    assert walk["before"] == walk["after"]
    assert data["alarms"] and not area["timezones"]
    text = (out / "report.md").read_text()
    assert "changed by closure" in text
    for stage in ("before", "after"):
        assert str(area[stage]["build_id"]) in text
        assert area[stage]["coverage"]["segments_by_source"] == {"block": 4}


def test_misspelled_departure_cannot_silently_run_untimed(tmp_path):
    path = tmp_path / "trips.csv"
    path.write_text(HEADER.replace("depart", "departure") + "rush,auto,0,0,1,2,2026-08-31T08:00")
    with pytest.raises(SchemaError, match="optional depart"):
        read_trips(path)


def test_rerun_one_trip(monkeypatch, tmp_path):
    demo._inputs(tmp_path)
    monkeypatch.setattr(validation, "build_image", lambda: None)
    monkeypatch.setattr(
        validation, "compare", lambda a, b, trips: [Change(t, None, None) for t in trips]
    )
    out = tmp_path / "check"
    monkeypatch.setattr(
        "sys.argv",
        [
            "ov",
            "compare",
            str(tmp_path / "before.toml"),
            str(tmp_path / "after.toml"),
            str(TRIPS),
            "--trip",
            "walk",
            "--out",
            str(out),
        ],
    )
    assert cli.main() == 0
    rows = json.loads((out / "report.json").read_text())["areas"]["local"]["trips"]
    assert [r["id"] for r in rows] == ["walk"]
    text = (out / "report.md").read_text()
    assert "Compared 1 trip." in text
    assert "Requested | 10.002000, 1.000000" in text
    assert "After | No route" in text


def test_endpoint_offsets_show_on_a_single_rerun():
    row = {
        "id": "commute",
        "mode": "auto",
        "depart": "2026-12-04T09:00",
        "start": [0, 0],
        "end": [1, 1],
        "before": None,
        "after": {"start": [0, 0.001], "end": [1, 1], "start_offset_m": 111.2, "end_offset_m": 0},
    }
    details = "\n".join(validation._endpoints(row))
    assert "0.000000, 0.001000 (111.2 m away)" in details
    assert "2026-12-04T09:00" in details


def test_comparison_shows_interpretations_even_when_counts_agree(
    project, tmp_path, monkeypatch, capsys
):
    from test_build import _ring

    cfg, _ = project(mine=_ring())
    enabled = tmp_path / "enabled.toml"
    enabled.write_text("infer_roundabouts = true\n" + cfg.read_text())
    monkeypatch.setattr(validation, "build_image", lambda: None)
    monkeypatch.setattr(
        validation, "compare", lambda a, b, trips: [Change(t, None, None) for t in trips]
    )
    out = tmp_path / "comparison"
    monkeypatch.setattr(
        "sys.argv", ["ov", "compare", str(cfg), str(enabled), str(TRIPS), "--out", str(out)]
    )
    assert cli.main() == 0
    text = (out / "report.md").read_text()
    assert "| Roundabout inference | off | on |" in text
    assert "| roundabout_from_geometry | 0 | 4 |" in text
    assert "| pedestrians_exempt_from_oneway | 4 | 4 |" in text
    assert "| 1 · mine | directional_no_mode | 4 | 4 |" in text
    area = json.loads((out / "report.json").read_text())["areas"]["local"]
    assert area["after"]["coverage"]["inferences_by_reason"]["roundabout_from_geometry"] == 4

    monkeypatch.setattr("sys.argv", ["ov", "build", str(cfg), "--out", str(tmp_path / "cli")])
    assert cli.main() == 0
    stdout = capsys.readouterr().out
    assert "roundabout inference: off" in stdout
    assert "inferences.parquet" in stdout
