"""Private, read-only handoff between global preparation and parallel conversion."""

import json
import shutil
from pathlib import Path

from . import manifest
from .sql import literal


def save(folder: Path, con, prepared: Path, admin: Path, parts: int, stats: dict, origin: dict):
    """Freeze exactly the state the next stage needs. Never copy SQL, paths or the work DB."""
    folder.mkdir(parents=True)
    segments = folder / "segments.parquet"
    shutil.copyfile(prepared, segments)
    con.execute("COPY rail TO ? (FORMAT parquet, COMPRESSION zstd)", [str(folder / "rail.parquet")])
    # Preserve the actual numeric IDs, including any seed chosen after a collision.
    con.execute(
        """COPY (WITH rules AS (SELECT unnest(prohibited_transitions) AS rule FROM read_parquet(?, hive_partitioning=false)),
                      steps AS (SELECT unnest(rule.sequence).connector_id AS id FROM rules)
                 SELECT DISTINCT id, node_of(id) AS node FROM steps)
           TO ? (FORMAT parquet, COMPRESSION zstd)""",
        [literal(segments), str(folder / "nodes.parquet")],
    )
    if admin.is_file():
        shutil.copyfile(admin, folder / admin.name)
    plan = {
        "format": 1,
        "parts": parts,
        "stats": stats,
        "origin": origin,
        "files": {p.name: manifest.digest(p) for p in folder.iterdir()},
    }
    path = folder / "plan.json"
    path.write_text(json.dumps(plan, indent=2) + "\n")
    # The final marker covers the options, part count and complete file inventory.
    marker = folder / "complete.tmp"
    marker.write_text(manifest.digest(path))
    marker.replace(folder / "complete")


def read(folder: Path) -> dict:
    path = folder / "plan.json"
    if not (folder / "complete").is_file() or (folder / "complete").read_text() != manifest.digest(
        path
    ):
        raise ValueError("incomplete checkpoint or changed plan")
    plan = json.loads(path.read_text())
    if plan["format"] != 1 or any(plan["origin"][k] != v for k, v in manifest.runtime().items()):
        raise ValueError("checkpoint needs the same converter and package versions")
    required = {"segments.parquet", "nodes.parquet", "rail.parquet"}
    if set(plan["files"]) not in (required, required | {"admins.parquet"}):
        raise ValueError("unexpected checkpoint inventory")
    for name, expected in plan["files"].items():
        if manifest.digest(folder / name) != expected:
            raise ValueError(f"damaged checkpoint file {name}")
    return plan
