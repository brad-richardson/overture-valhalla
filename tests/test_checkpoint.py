"""A checkpoint can travel to another process without the config, data or work DB."""

import json
import shutil
import subprocess
import sys

import duckdb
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


@pytest.mark.parametrize("damage", ["complete", "segments.0000.parquet", "plan.json", "version"])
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


def test_hive_paths_cannot_override_internal_columns(project, tmp_path):
    cfg, _ = project(mine=[road("original", LINE, ENDS)])
    out = tmp_path / "source=wrong" / "first"
    save = tmp_path / "release=2026-12-16.0" / "prepared"
    scratch = tmp_path / "part=1" / "id=wrong"
    expected = [("mine", 1)]
    assert loader.build(cfg, out, save=save, scratch=scratch)["rows"] == expected
    moved = tmp_path / "city=london" / "id=wrong" / "moved"
    moved.parent.mkdir(parents=True)
    save.rename(moved)
    again = tmp_path / "segment_id=wrong" / "retry"
    assert loader.resume(moved, again)["rows"] == expected
    with duckdb.connect() as con:
        for folder in (out, again):
            assert con.execute(
                "SELECT segment_id, source FROM read_parquet(?, hive_partitioning=false)",
                [str(folder / "way_map.parquet")],
            ).fetchall() == [("original", "mine")]


def test_resume_does_not_replace_concurrent_output(project, tmp_path, monkeypatch):
    cfg, out = project(mine=[road("original", LINE, ENDS)])
    folder = tmp_path / "save"
    loader.build(cfg, out, save=folder)
    target = tmp_path / "retry"
    finish = loader._finish

    def competing_build(*args, **kwargs):
        target.mkdir()
        (target / "ways.0000.tsv").write_text("other")
        return finish(*args, **kwargs)

    monkeypatch.setattr(loader, "_finish", competing_build)
    with pytest.raises(OSError):
        loader.resume(folder, target)
    assert (target / "ways.0000.tsv").read_text() == "other"
    assert not (target / "manifest.json").exists()


def test_checkpoint_reads_the_verified_directory_literally(project, tmp_path):
    cfg, out = project(mine=[road("other", LINE, ENDS)])
    loader.build(cfg, out, save=tmp_path / "save1")
    cfg, out = project(mine=[road("verified", LINE, ENDS)])
    folder = tmp_path / "save[1]"
    loader.build(cfg, out, save=folder, scratch=tmp_path / "scratch[1]")
    again = tmp_path / "retry"
    loader.resume(folder, again)
    assert parquet(again / "way_map.parquet")[0]["segment_id"] == "verified"


def test_portable_workers_and_retry_resolve_cross_part_rules(project, tmp_path, monkeypatch):
    from conftest import point
    from test_build import BACKWARD, _branch

    monkeypatch.setattr(loader, "PART", 1)
    sign = {
        "labels": [{"value": "Boston", "type": "unknown"}],
        "symbols": None,
        "from_connector_id": "a",
        "to_segment_id": "right",
        "to_connector_id": "j",
        "final_heading": "forward",
    }
    cfg, control = project(
        mine=[
            road(
                "incoming",
                [(0, 0), (0.002, 0)],
                [("a", 0.0), ("j", 1.0)],
                cls="motorway",
                prohibited_transitions=[ban(("j", "right"))],
                destinations=[sign],
                access_restrictions=[BACKWARD],
            ),
            _branch("right", -0.0002),
            _branch("left", 0.0002),
        ],
        points=[point("motorway_junction", (0.002, 0), ref__left="4", ref__right="5")],
    )
    loader.build(cfg, control)
    plan, parts = tmp_path / "plan", tmp_path / "part=1" / "saved[1]"
    monkeypatch.setattr(sys, "argv", ["ov", "prepare", str(cfg), "--out", str(plan)])
    assert cli.main() == 0
    assert json.loads((plan / "plan.json").read_text())["parts"] == 3
    assert not list(plan.glob("ways.*"))
    cfg.unlink()
    for i in (2, 0):
        worker = tmp_path / f"worker-{i}"
        worker.mkdir()
        for name in ("plan.json", "complete", f"segments.{i:04}.parquet"):
            shutil.copyfile(plan / name, worker / name)
        monkeypatch.setattr(
            sys, "argv", ["ov", "convert-part", str(worker), str(i), "--parts", str(parts)]
        )
        assert cli.main() == 0
        (plan / f"segments.{i:04}.parquet").unlink()
    # Simulate a crash during the remaining worker. Only the two committed parts survive.
    out = tmp_path / "assembled"
    with monkeypatch.context() as m:

        def interrupt(*args):
            raise RuntimeError("interrupted")

        m.setattr(loader.checkpoint, "save_part", interrupt)
        with pytest.raises(RuntimeError, match="interrupted"):
            loader.resume(plan, out, cache=parts)
    assert not out.exists()
    assert sorted(p.name for p in parts.iterdir()) == ["0000", "0002"]
    before = (parts / "0000/complete").stat().st_mtime_ns
    monkeypatch.setattr(
        sys, "argv", ["ov", "resume", str(plan), "--out", str(out), "--parts", str(parts)]
    )
    assert cli.main() == 0
    assert before == (parts / "0000/complete").stat().st_mtime_ns
    original, assembled = [
        json.loads((root / "manifest.json").read_text()) for root in (control, out)
    ]
    assert original["build_id"] != assembled["build_id"]
    assert original["coverage"] == assembled["coverage"]
    assert assembled["coverage"]["counts"]["turn restrictions"] == 1
    assert assembled["coverage"]["counts"]["signs"] == 2
    assert original["files"].keys() == assembled["files"].keys()
    for name in original["files"]:
        assert parquet(control / name) == parquet(out / name)
    # Final assembly needs only the global inputs and verified parts.
    (plan / "segments.0001.parquet").unlink()
    assert loader.resume(plan, tmp_path / "again", cache=parts)["ways"] == 3


@pytest.mark.parametrize("damage", ["other plan", "part number", "marker", "rules", "waynodes"])
def test_resume_rejects_unverified_parts(project, tmp_path, damage):
    cfg, out = project(mine=[road("one", LINE, ENDS)])
    plan, cache = tmp_path / "save", tmp_path / "parts"
    loader.build(cfg, plan, prepare_only=True)
    loader.convert_part(plan, 0, cache)
    part = cache / "0000"
    if damage == "other plan":
        cfg, out = project(mine=[road("two", LINE, ENDS)])
        plan = tmp_path / "other"
        loader.build(cfg, plan, prepare_only=True)
    elif damage == "part number":
        data = json.loads((part / "plan.json").read_text())
        data["part"] = 1
        loader.checkpoint._seal(part, data)
    elif damage == "marker":
        (part / "complete").unlink()
    elif damage == "rules":
        (part / "rules.0000.parquet").unlink()
    else:
        (part / "waynodes.0000.parquet").write_bytes(b"broken")
    with pytest.raises(loader.SchemaError, match="cannot resume"):
        loader.resume(plan, out, cache=cache)
    assert not out.exists()


def test_worker_rejects_invalid_paths_and_mismatched_inputs(project, tmp_path):
    cfg, out = project(mine=[road("one", LINE, ENDS)])
    plan, cache = tmp_path / "save", tmp_path / "parts"
    loader.build(cfg, plan, prepare_only=True)
    for i in (-1, 1):
        with pytest.raises(loader.SchemaError, match="outside plan"):
            loader.convert_part(plan, i, cache)
    with pytest.raises(loader.SchemaError, match="separate"):
        loader.convert_part(plan, 0, plan / "parts")
    with pytest.raises(loader.SchemaError, match="separate"):
        loader.resume(plan, out, cache=out)
    (plan / "segments.0000.parquet").write_bytes(b"tampered")
    with pytest.raises(loader.SchemaError, match="damaged"):
        loader.convert_part(plan, 0, cache)
    assert not cache.exists()


def test_part_order_and_coverage_across_rail_gap(project, tmp_path, monkeypatch):
    from test_build import limit

    monkeypatch.setattr(loader, "PART", 1)
    cfg, out = project(
        mine=[
            road("split", LINE, ENDS, speed_limits=[limit(30, between=[0.0, 0.5])]),
            road("rail", LINE, [], subtype="rail", cls="subway"),
            road("last", LINE, ENDS),
        ],
        options='setup = ["SET threads = 1"]',
    )
    plan, cache = tmp_path / "save", tmp_path / "cache"
    assert loader.build(cfg, plan, prepare_only=True)["parts"] == 3
    assert parquet(plan / "segments.0001.parquet") == []
    for part in (2, 1, 0):
        loader.convert_part(plan, part, cache)
    assert loader.resume(plan, out, cache=cache)["rows"] == [("mine", 2)]
    rows = parquet(out / "way_map.parquet")
    assert [r["segment_id"] for r in rows] == ["split", "split", "last"]
    assert [r["way_id"] for r in rows] == [1, 2, 2 * (loader.MAX_WAY_ID // 3) + 1]
    files = json.loads((out / "manifest.json").read_text())["files"]
    assert files == {p.name: manifest.digest(p) for p in out.glob("*.parquet")}
    (cache / "0000/ways.0000.parquet").write_bytes(b"modified")
    assert manifest.digest(out / "ways.0000.parquet") == files["ways.0000.parquet"]


def test_repeated_vertex_keeps_one_matched_point_per_segment(project, tmp_path):
    from conftest import point

    cfg, _ = project(
        mine=[road("loop", LINE + LINE[1:], ENDS), road("other", LINE, ENDS)],
        points=[point("stop", LINE[1], direction="backward")],
    )
    plan = tmp_path / "plan"
    loader.build(cfg, plan, prepare_only=True)
    assert {r["id"]: len(r["points"]) for r in parquet(plan / "segments.0000.parquet")} == {
        "loop": 1,
        "other": 1,
    }


def test_missing_prepared_part_is_not_a_rail_gap(project, tmp_path, monkeypatch):
    from pathlib import Path

    cfg, _ = project(mine=[road("road", LINE, ENDS)])
    plan = tmp_path / "plan"
    glob = Path.glob

    def missing_partition(path, pattern):
        if path.name == "part=0":
            return iter(())
        return glob(path, pattern)

    monkeypatch.setattr(Path, "glob", missing_partition)
    with pytest.raises(loader.SchemaError, match="prepared part 0"):
        loader.build(cfg, plan, prepare_only=True)
    assert not plan.exists()


def test_resolver_preserves_rule_order_and_duplicates_across_parts(project, tmp_path, monkeypatch):
    from overture_valhalla import records

    def sign(label):
        return {
            "labels": [{"value": label, "type": "unknown"}],
            "symbols": None,
            "from_connector_id": "a",
            "to_segment_id": "exit",
            "to_connector_id": "b",
            "final_heading": "forward",
        }

    monkeypatch.setattr(loader, "PART", 1)
    monkeypatch.setattr(records, "GROUP", 2)
    turns = [ban(("b", "exit"))] * 260
    cfg, out = project(
        mine=[
            road(
                "z",
                LINE,
                ENDS,
                destinations=[sign("West"), sign("North")],
                prohibited_transitions=turns,
            ),
            road("a", LINE, ENDS, destinations=[sign("West"), sign("East")]),
            road("exit", [LINE[-1], (0.003, 0)], [("b", 0.0), ("c", 1.0)]),
        ],
    )
    plan, parts = tmp_path / "plan", tmp_path / "parts"
    loader.build(cfg, plan, prepare_only=True)
    for part in (2, 1, 0):
        loader.convert_part(plan, part, parts)
    result = loader.resume(plan, out, cache=parts)
    assert result["turn restrictions"] == len(turns)
    assert len(parquet(out / "restrictions.0003.parquet")) == len(turns)
    (row,) = parquet(out / "signs.0003.parquet")
    assert row["forward"] == "West;North;East"
    for name in ("pieces", "branches", "rules", "labels"):
        assert not list(out.glob(f"{name}.*"))


def test_part_versions_and_optional_export(project, tmp_path, monkeypatch):
    cfg, out = project(mine=[road("street", LINE, ENDS)])
    plan, cache = tmp_path / "plan", tmp_path / "cache"
    loader.build(cfg, plan, prepare_only=True)
    loader.convert_part(plan, 0, cache)
    part = cache / "0000"
    receipt = json.loads((part / "plan.json").read_text())
    prepared = json.loads((plan / "plan.json").read_text())
    assert receipt["format"] == prepared["format"] == 3
    assert receipt["routing_rules"] == prepared["routing_rules"] == 1
    assert receipt["producer"] == {
        "name": "python",
        "version": prepared["origin"]["python_source_sha256"],
    }
    assert "way_map.0000.parquet" not in receipt["files"]
    for key, invalid in (("format", 2), ("routing_rules", 0), ("producer", {"name": "unknown"})):
        loader.checkpoint._seal(part, {**receipt, key: invalid})
        with pytest.raises(loader.SchemaError, match="incompatible|producer"):
            loader.resume(plan, out, cache=cache)
        assert not out.exists()
    producer = {"name": "another", "version": "1.2.3"}
    loader.checkpoint._seal(part, {**receipt, "producer": producer})
    monkeypatch.setattr(
        sys,
        "argv",
        ["ov", "resume", str(plan), "--out", str(out), "--parts", str(cache), "--no-way-map"],
    )
    assert cli.main() == 0
    data = json.loads((out / "manifest.json").read_text())
    assert data["workers"] == [producer]
    assert data["format"] == 3 and data["routing_rules"] == 1
    assert "way_map.parquet" not in data["files"] and not (out / "way_map.parquet").exists()
    (way,) = parquet(out / "ways.0000.parquet")
    assert (way["segment_id"], way["source"], way["from_frac"], way["to_frac"]) == (
        "street",
        "mine",
        0,
        1,
    )


@pytest.mark.parametrize(
    "projection",
    [
        "* EXCLUDE (source)",
        "* REPLACE (way_id + 1 AS way_id)",
        "* REPLACE (2::DOUBLE AS from_frac)",
    ],
)
def test_resume_rejects_valid_checksums_with_incompatible_ways(project, tmp_path, projection):
    cfg, out = project(mine=[road("one", LINE, ENDS)])
    plan, cache = tmp_path / "plan", tmp_path / "parts"
    loader.build(cfg, plan, prepare_only=True)
    loader.convert_part(plan, 0, cache)
    part = cache / "0000"
    ways = part / "ways.0000.parquet"
    temp = tmp_path / "bad.parquet"
    duckdb.execute(
        f"COPY (SELECT {projection} FROM read_parquet(?)) TO ? (FORMAT parquet)",
        [str(ways), str(temp)],
    )
    temp.replace(ways)
    receipt = json.loads((part / "plan.json").read_text())
    receipt["files"][ways.name] = manifest.digest(ways)
    loader.checkpoint._seal(part, receipt)
    with pytest.raises(loader.SchemaError, match="incompatible"):
        loader.resume(plan, out, cache=cache)
    assert not out.exists()
