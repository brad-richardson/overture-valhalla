"""Builds real tiles with Docker and routes on them with the stock Valhalla image."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import road, when

from overture_valhalla.loader import build
from overture_valhalla.lookup import route

ROOT = Path(__file__).parent.parent
BUILDER, STOCK = "overture-valhalla-builder:3.9.3", "ghcr.io/valhalla/valhalla:3.9.3"
pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(not shutil.which("docker"), reason="needs docker"),
]


@pytest.fixture(scope="module")
def image():
    subprocess.run(["docker", "build", "-q", "-t", BUILDER, ROOT / "docker"], check=True)


@pytest.fixture
def tiles(project, image, tmp_path):
    """Build tiles for the given sources. Returns a function that drives between points."""
    volume = f"overture-valhalla-test-{tmp_path.name}"

    def start(**sources):
        cfg, out = project(**sources)
        build(cfg, out)
        subprocess.run(
            ["docker", "run", "--rm", "-v", f"{out}:/load:ro", "-v", f"{volume}:/tiles", BUILDER],
            check=True, capture_output=True,
        )  # fmt: skip

        def call(action, body):
            done = subprocess.run(
                ["docker", "run", "--rm", "-v", f"{volume}:/tiles:ro", "--entrypoint",
                 "valhalla_service", STOCK, "/tiles/valhalla.json", action, json.dumps(body)],
                check=False, capture_output=True, text=True,
            )  # fmt: skip
            replies = [x for x in done.stdout.splitlines() if x.startswith("{")]
            assert replies, done.stdout + done.stderr
            return json.loads(replies[-1])

        def drive(*points):
            return [s["id"] for s in route(call, out / "way_map.parquet", list(points))["segments"]]

        return drive

    yield start
    subprocess.run(["docker", "volume", "rm", "-f", volume], check=False, capture_output=True)


# A block: south side a-b, east side b-c, north side d-c, west side a-d. 0.01 degrees is 1.1 km.
A, B, C, D = (10.0, 1.0), (10.01, 1.0), (10.01, 1.01), (10.0, 1.01)
NEAR_A, NEAR_D = (10.002, 1.0), (10.002, 1.01)


def block(**south):
    return [
        road("south", [A, B], [("a", 0.0), ("b", 1.0)], **south),
        road("east", [B, C], [("b", 0.0), ("c", 1.0)]),
        road("north", [D, C], [("d", 0.0), ("c", 1.0)]),
    ]


def test_sources_join_at_shared_connectors_and_keep_their_ids(tiles):
    assert tiles(public=block())(NEAR_A, NEAR_D) == ["south", "east", "north"]
    west = [road("west/road 1", [A, D], [("a", 0.0), ("d", 1.0)], cls="service")]
    assert tiles(public=block(), other=west)(NEAR_A, NEAR_D) == ["south", "west/road 1", "north"]


def test_one_way_and_turn_restriction_are_respected(tiles):
    west = road("west", [A, D], [("a", 0.0), ("d", 1.0)])
    assert tiles(public=[*block(), west])(NEAR_A, NEAR_D) == ["south", "west", "north"]

    backward = [{"access_type": "denied", "when": when(heading="backward"), "between": None}]
    one_way = tiles(public=[*block(access_restrictions=backward), west])
    assert one_way(NEAR_A, NEAR_D) == ["south", "east", "north"]

    no_turn = [{"sequence": [{"connector_id": "a", "segment_id": "west"}], "between": None,
                "final_heading": "forward", "when": when(heading="backward")}]  # fmt: skip
    banned = tiles(public=[*block(prohibited_transitions=no_turn), west])
    assert banned(NEAR_A, NEAR_D) == ["south", "east", "north"]
