"""Build tiles and run temporary, loopback-only stock Valhalla services with Docker."""

import os
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from .loader import cores
from .lookup import Call, ValhallaError, http

SUPPORTED = ("3.9.0", "3.9.1", "3.9.2", "3.9.3")
DEFAULT = SUPPORTED[-1]
VERSION = os.environ.get("VALHALLA_VERSION") or DEFAULT
PREBUILT = os.environ.get("OV_BUILDER_IMAGE")
BUILDER = PREBUILT or f"overture-valhalla-builder:{VERSION}"
STOCK = f"ghcr.io/valhalla/valhalla:{VERSION}"


def _docker(*args: str | Path) -> str:
    done = subprocess.run(["docker", *map(str, args)], check=False, capture_output=True, text=True)
    if done.returncode:
        raise ValhallaError(f"docker {args[0]} failed:\n{(done.stdout + done.stderr)[-2000:]}")
    return done.stdout.strip()


def build_image() -> str:
    """Use an explicitly selected local image, or build the packaged writer."""
    if VERSION not in SUPPORTED:
        raise ValhallaError(f"Unsupported Valhalla {VERSION}. Choose from {', '.join(SUPPORTED)}.")
    if PREBUILT:
        label = '{{ index .Config.Labels "io.overture-valhalla.valhalla-version" }}'
        version = _docker("image", "inspect", "--format", label, BUILDER)
        if version != VERSION:
            raise ValhallaError(
                f"{BUILDER} needs a tile writer for Valhalla {VERSION}, got {version!r}"
            )
        return BUILDER
    context = Path(__file__).with_name("docker").resolve()
    if not (context / "Dockerfile").exists():
        raise ValhallaError("The packaged tile writer is missing. Reinstall overture-valhalla.")
    _docker("build", "-q", "-t", BUILDER, "--build-arg", f"VALHALLA_VERSION={VERSION}", context)
    return BUILDER


def _zones(enabled: bool) -> list[str]:
    """Use the same optional, read-only Valhalla database across comparison builds."""
    supplied = os.environ.get("OV_TIMEZONE_DB")
    if not enabled or not supplied:
        return []
    path = Path(supplied).resolve()
    if not path.is_file() or not path.stat().st_size:
        raise ValhallaError("OV_TIMEZONE_DB must point to a nonempty time zone database")
    return ["-v", f"{path}:/tiles/timezones.sqlite:ro"]


@contextmanager
def serve(
    built: Path,
    *,
    timezones: bool = False,
    threads: int | None = None,
    tiles: Path | None = None,
    coverage: bool = False,
) -> Iterator[Call]:
    """Build and serve the graph. For repeatability checks, keep tiles in a new directory."""

    name = f"overture-valhalla-compare-{uuid.uuid4().hex[:8]}"
    make = [
        *_zones(timezones), "-e", f"CHECK_COVERAGE={int(coverage)}",
        "-e", f"TIMEZONES={int(timezones)}", "-e", f"EXPECTED_VALHALLA_VERSION={VERSION}",
        "-v", f"{built.resolve()}:/load:ro", BUILDER,
    ]  # fmt: skip
    if threads is not None:
        make[:0] = ["-e", f"THREADS={threads}"]
    if tiles is not None:
        # The writer replaces /tiles/graph. Never bind an existing folder.
        tiles.mkdir()
        make[:0] = ["--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tiles"]
    with _service(name, make, tiles) as call:
        yield call


# The same settings as docker/build_tiles.sh, so the two builds differ only in their data. The
# admin database, for countries, states and the side traffic keeps to, comes from the boundaries in
# the OSM file. Valhalla's country rules for who may use what are left off, as here.
_OSM = """set -e
mkdir -p /tiles/graph
zones=
if [ "$TIMEZONES" = 1 ]; then
  zones=/tiles/timezones.sqlite
  if [ ! -s "$zones" ]; then
    (cd /tmp && valhalla_build_timezones > "$zones")
  fi
fi
valhalla_build_config --mjolnir-tile-dir /tiles/graph --mjolnir-tile-extract '' \\
  --mjolnir-traffic-extract '' --mjolnir-admin /tiles/admin.sqlite --mjolnir-timezone "$zones" \\
  --mjolnir-data-processing-apply-country-overrides False \\
  --mjolnir-concurrency "$(nproc)" > /tiles/valhalla.json
valhalla_build_admins -c /tiles/valhalla.json /osm.pbf
valhalla_build_tiles -c /tiles/valhalla.json /osm.pbf"""


@contextmanager
def serve_osm(pbf: Path, *, timezones: bool = False) -> Iterator[Call]:
    """Make tiles with Valhalla's own build from an OSM file, and run Valhalla on them until done.

    For comparison only: this is how Valhalla is usually built, which Overture data should match.
    The file needs whole boundaries for the countries and states it is in.
    """
    name = f"overture-valhalla-compare-{uuid.uuid4().hex[:8]}"
    make = [
        *_zones(timezones), "-e", f"TIMEZONES={int(timezones)}", "-v", f"{pbf.resolve()}:/osm.pbf:ro",
        "--entrypoint", "bash", STOCK, "-c", _OSM,
    ]  # fmt: skip
    with _service(name, make) as call:
        yield call


@contextmanager
def _service(
    name: str,
    make: list[str],
    tiles: Path | None = None,
    *,
    on_built: Callable[[str], None] | None = None,
) -> Iterator[Call]:
    mount = f"{tiles.resolve() if tiles else name}:/tiles"
    try:
        log = _docker("run", "--rm", "--name", name, "-v", mount, *make)
        if on_built:
            on_built(log)
        _docker("run", "-d", "--name", name, "-p", "127.0.0.1::8002", "-v", f"{mount}:ro",
                "--entrypoint", "valhalla_service", STOCK, "/tiles/valhalla.json",
                str(cores()))  # fmt: skip
        call = http(f"http://{_docker('port', name, '8002').splitlines()[0]}")
        for _ in range(60):
            try:
                version = call("status", {}).get("version")
                break
            except (ValhallaError, OSError):
                time.sleep(0.5)
        else:
            raise ValhallaError(f"Valhalla did not start:\n{_docker('logs', name)[-2000:]}")
        if version != VERSION:
            raise ValhallaError(
                f"Expected Valhalla {VERSION}, service reports {version!r}. Check {STOCK}."
            )
        yield call
    finally:
        subprocess.run(["docker", "rm", "-f", name], check=False, capture_output=True)
        if tiles is None:
            subprocess.run(["docker", "volume", "rm", "-f", name], check=False, capture_output=True)
