"""A checkpoint can travel to another process without the config, data or work DB."""

import json
import shutil
import subprocess
import sys

import pytest
from conftest import parquet, road
from test_build import ENDS, LINE, ban

from overture_valhalla import cli, loader, manifest


def test_resume_after_moving_a_checkpoint_without_sources(project, tmp_path, monkeypatch):
    monkeypatch.setattr(loader, "PART", 1)
    rows = [
        road("1", LINE, ENDS, prohibited_transitions=[ban(("b", "2"))]),
        road("2", [LINE[-1], (0.003, 0)], [("b", 0.0), ("c", 1.0)]),
        road("rail", LINE, [], subtype="rail", cls="subway"),
    ]
    cfg, out = project(mine=rows, options='setup = ["SELECT 1 AS private_statement"]')
    folder = tmp_path / "save"
    scratch = tmp_path / "scratch"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ov",
            "build",
            str(cfg),
            "--out",
            str(out),
            "--checkpoint",
            str(folder),
            "--scratch",
            str(scratch),
        ],
    )
    assert cli.main() == 0
    assert not list(scratch.iterdir())
    assert "private_statement" not in (folder / "plan.json").read_text()
    cfg.unlink()
    (tmp_path / "mine.parquet").unlink()
    moved = tmp_path / "moved"
    shutil.move(folder, moved)
    again = tmp_path / "again"
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from overture_valhalla.cli import main; raise SystemExit(main())",
            "resume",
            str(moved),
            "--out",
            str(again),
        ],
        check=True,
    )
    first, second = [json.loads((p / "manifest.json").read_text()) for p in (out, again)]
    assert first["build_id"] != second["build_id"]
    for k in ["sources", "config_sha256", "versions", "coverage", "options"]:
        assert first[k] == second[k]
    assert first["coverage"]["counts"]["turn restrictions"] == 1
    for name in first["files"]:
        if name.endswith(".parquet"):
            assert parquet(out / name) == parquet(again / name)
        else:
            assert (out / name).read_bytes() == (again / name).read_bytes()


def test_restart_after_conversion_failure_preserves_previous_build(project, tmp_path, monkeypatch):
    cfg, out = project(mine=[road("old", LINE, ENDS)])
    loader.build(cfg, out)
    before = {p.name: manifest.digest(p) for p in out.iterdir()}
    cfg, out = project(mine=[road("new", LINE, ENDS)])
    folder = tmp_path / "save"

    def fail(*args, **kwargs):
        raise RuntimeError("interruption")

    with monkeypatch.context() as m:
        m.setattr(loader, "flatten", fail)
        with pytest.raises(RuntimeError, match="interruption"):
            loader.build(cfg, out, save=folder)
    assert before == {p.name: manifest.digest(p) for p in out.iterdir()}
    assert loader.resume(folder, tmp_path / "retry")["ways"] == 1
    assert parquet(tmp_path / "retry/way_map.parquet")[0]["segment_id"] == "new"
    with pytest.raises(loader.SchemaError, match="new output"):
        loader.resume(folder, out)
    with pytest.raises(loader.SchemaError, match="new checkpoint"):
        loader.build(cfg, out, save=folder)


@pytest.mark.parametrize("damage", ["complete", "segments.parquet", "plan.json", "version"])
def test_damaged_or_incompatible_checkpoint_is_refused(project, tmp_path, damage, monkeypatch):
    cfg, out = project(mine=[road("1", LINE, ENDS)])
    folder = tmp_path / "save"
    loader.build(cfg, out, save=folder)
    if damage == "version":
        monkeypatch.setattr(manifest, "runtime", lambda: {"python_source_sha256": "changed"})
    else:
        (folder / damage).write_bytes(b"broken")
    with pytest.raises(loader.SchemaError, match="cannot resume"):
        loader.resume(folder, tmp_path / "retry")
    assert not (tmp_path / "retry").exists()


def test_part_overflow_stops_conversion(project, monkeypatch):
    monkeypatch.setattr(loader, "MAX_WAY_ID", 2)
    cfg, out = project(mine=[road("1", LINE, ENDS), road("2", LINE, ENDS)])
    with pytest.raises(loader.SchemaError, match="way IDs"):
        loader.build(cfg, out)
    assert not out.exists()


def test_empty_road_selection_keeps_rail_diagnostic(project):
    cfg, out = project(mine=[road("train", LINE, [], subtype="rail", cls="subway")])
    loader.build(cfg, out)
    assert parquet(out / "way_map.parquet") == []
    assert parquet(out / "skipped.parquet") == [
        {"source": "mine", "reason": "rail segment", "segment_id": "train"}
    ]
