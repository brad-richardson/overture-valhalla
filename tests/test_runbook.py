"""Prebuilt image selection and smoke checks for a candidate routing service."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from overture_valhalla import compare
from overture_valhalla.lookup import ValhallaError

ROOT = Path(__file__).resolve().parents[1]


def test_smoke_help(monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(ROOT / "examples"))
    import smoke

    monkeypatch.setattr("sys.argv", ["smoke.py", "--help"])
    with pytest.raises(SystemExit) as exc:
        smoke.main()
    assert exc.value.code == 0 and "lon1 lat1 lon2 lat2" in capsys.readouterr().out


def test_writer_notice_matches_project_license():
    assert (ROOT / "docker/LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()


@pytest.mark.parametrize("version", [compare.VERSION, "", "wrong"])
def test_prebuilt_skips_compilation_and_checks_version(monkeypatch, version):
    selected = "registry.example/builder@sha256:" + "a" * 64
    monkeypatch.setattr(compare, "BUILDER", selected)
    monkeypatch.setattr(compare, "PREBUILT", selected)

    def docker(*args):
        assert args[:2] == ("image", "inspect")
        assert args[-1] == selected
        return version

    monkeypatch.setattr(compare, "_docker", docker)
    if version == compare.VERSION:
        assert compare.build_image() == selected
    else:
        with pytest.raises(ValhallaError, match="Valhalla"):
            compare.build_image()


@pytest.mark.docker
@pytest.mark.skipif(not shutil.which("docker"), reason="needs docker")
def test_prebuilt_compose_and_image(image):
    # No registry access. Inspect the Compose definition and run only the writer entrypoint.
    env = {**os.environ, "OV_BUILDER_IMAGE": image, "TILE_MEMORY": "1g"}
    config = subprocess.check_output(
        ["docker", "compose", "config", "--images"], cwd=ROOT, env=env, text=True
    )
    assert set(config.splitlines()) == {image, compare.STOCK}
    run = ["docker", "run", "--rm", "--network=none"]
    notices = subprocess.check_output(
        [*run, "--entrypoint", "cat", image, "/usr/local/share/doc/valhalla/COPYING",
         "/usr/local/share/doc/overture-valhalla/LICENSE"], text=True
    )  # fmt: skip
    assert "Valhalla contributors" in notices and "Brad Richardson" in notices
    result = subprocess.run(
        [*run, "-e", "EXPECTED_VALHALLA_VERSION=wrong", image],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode and f"writer is for Valhalla {compare.VERSION}" in result.stderr


@pytest.mark.parametrize(
    "options, error",
    [
        (["--expect", "road"], ""),
        (["--expect", "river"], "skips expected segment"),
        (["--max-snap-m", "1"], "route snaps"),
        (["--max-km", "0.01"], "route is"),
    ],
)
def test_smoke_check(monkeypatch, tmp_path, capsys, options, error):
    monkeypatch.syspath_prepend(str(ROOT / "examples"))
    import smoke

    def route(call, way_map, points, mode):
        assert way_map == tmp_path / "way_map.parquet"
        assert points == [[0.0001, 0], [0.001, 0]]
        # The returned route starts at 0,0 and ends at 0.001,0.
        return {
            "segments": [{"id": "road"}],
            "trip": {"legs": [{"shape": "???o}@"}], "summary": {"length": 0.111}},
        }

    argv = ["smoke.py", "http://localhost:8002", str(tmp_path), "0.0001", "0", "0.001", "0"]
    monkeypatch.setattr("sys.argv", [*argv, "--max-km", "1", *options])
    monkeypatch.setattr(smoke, "route", route)
    monkeypatch.setattr(smoke, "map_id", lambda path: 42)
    status = smoke.main()
    text = capsys.readouterr()
    if error:
        assert status == 1 and error in text.err
    else:
        assert status == 0 and "build 42" in text.out
