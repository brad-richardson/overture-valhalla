"""Keep the supported releases, build stages and real routing jobs in sync."""

import json
import re
from pathlib import Path

import pytest

from overture_valhalla import runtime
from overture_valhalla.lookup import ValhallaError

ROOT = Path(__file__).resolve().parents[1]


def test_release_matrix_matches_pinned_stages_and_defaults():
    dockerfile = (ROOT / "docker/Dockerfile").read_text()
    stages = [line for line in dockerfile.splitlines() if line.startswith("FROM ghcr.io/")]
    assert len(stages) == len(runtime.SUPPORTED)
    for version, line in zip(runtime.SUPPORTED, stages, strict=True):
        tag = re.escape(version)
        assert re.fullmatch(
            rf"FROM ghcr\.io/valhalla/valhalla:{tag}@sha256:[0-9a-f]{{64}} AS valhalla-{tag}", line
        ), line
    assert f"ARG VALHALLA_VERSION={runtime.DEFAULT}" in dockerfile.splitlines()
    compose = (ROOT / "compose.yml").read_text()
    assert set(re.findall(r"VALHALLA_VERSION:-([^}]+)", compose)) == {runtime.DEFAULT}

    workflow = (ROOT / ".github/workflows/tests.yml").read_text()
    matrix = re.search(r"^ +valhalla: (\[.*\])", workflow, re.MULTILINE)
    assert matrix and json.loads(matrix[1]) == list(runtime.SUPPORTED)


@pytest.mark.parametrize("prebuilt", [None, "local:experimental"])
def test_unsupported_version_fails_before_running_docker(monkeypatch, prebuilt):
    monkeypatch.setattr(runtime, "VERSION", "latest")
    monkeypatch.setattr(runtime, "PREBUILT", prebuilt)
    monkeypatch.setattr(runtime, "_docker", lambda *args: pytest.fail("unexpected Docker call"))
    with pytest.raises(ValhallaError, match="Unsupported Valhalla latest"):
        runtime.build_image()


@pytest.mark.parametrize("status", [{}, {"version": "3.8.3"}])
def test_wrong_service_version_stops_before_routing(monkeypatch, tmp_path, status):
    commands = []

    def docker(*args):
        commands.append(args)
        return "127.0.0.1:1234" if args[0] == "port" else ""

    monkeypatch.setattr(runtime, "_docker", docker)
    monkeypatch.setattr(runtime, "http", lambda url: lambda action, body: status)
    monkeypatch.setattr(
        runtime.subprocess, "run", lambda args, **kwargs: commands.append(tuple(args[1:]))
    )
    with pytest.raises(ValhallaError, match="service reports"), runtime.serve(tmp_path):
        pytest.fail("unexpected route")
    assert f"EXPECTED_VALHALLA_VERSION={runtime.VERSION}" in commands[0]
    assert commands[-2][:2] == ("rm", "-f")
    assert commands[-1][:3] == ("volume", "rm", "-f")


def test_time_zone_database_is_optional_and_read_only(monkeypatch, tmp_path):
    path = tmp_path / "my zones.sqlite"
    monkeypatch.setenv("OV_TIMEZONE_DB", str(path))
    assert runtime._zones(False) == []
    with pytest.raises(ValhallaError, match="OV_TIMEZONE_DB"):
        runtime._zones(True)
    path.touch()
    with pytest.raises(ValhallaError, match="nonempty"):
        runtime._zones(True)
    path.write_bytes(b"database")
    assert runtime._zones(True) == ["-v", f"{path}:/tiles/timezones.sqlite:ro"]
