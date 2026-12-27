"""Verified handoffs between preparation, independent conversion and global resolution."""

import hashlib
import json
import shutil
from collections import Counter
from pathlib import Path

import duckdb

from . import manifest, records
from .graph import Batch, Branch, Piece
from .sql import literal, quote


def shard(part: int) -> str:
    return f"segments.{part:04}.parquet"


def _seal(folder, data):
    path = folder / "plan.json"
    path.write_text(json.dumps(data, indent=2) + "\n")
    marker = folder / "complete.tmp"
    marker.write_text(manifest.digest(path))
    marker.replace(folder / "complete")


def _open(folder):
    raw = (folder / "plan.json").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if (folder / "complete").read_text() != digest:
        raise ValueError(f"incomplete checkpoint or changed plan in {folder}")
    return {**json.loads(raw), "digest": digest}


def _inventory(folder):
    return {p.name: manifest.digest(p) for p in sorted(folder.glob("*.parquet"))}


def verify(folder, plan, name):
    if manifest.digest(folder / name) != plan["files"][name]:
        raise ValueError(f"damaged checkpoint file {folder / name}")


def save(folder: Path, con, admin: Path, plan: dict):
    """One independently verifiable input per worker, plus global tables for the resolver."""
    if folder != admin.parent and admin.is_file():
        shutil.copyfile(admin, folder / admin.name)
    con.execute("COPY rail TO ? (FORMAT parquet, COMPRESSION zstd)", [str(folder / "rail.parquet")])
    # Preserve numeric IDs, including any seed chosen after a collision.
    con.execute(
        """COPY (WITH rules AS (SELECT unnest(prohibited_transitions) AS rule FROM segments),
                      steps AS (SELECT unnest(rule.sequence).connector_id AS id FROM rules)
                 SELECT DISTINCT id, node_of(id) AS node FROM steps)
           TO ? (FORMAT parquet, COMPRESSION zstd)""",
        [str(folder / "nodes.parquet")],
    )
    _seal(
        folder,
        {
            "format": 2,
            **plan,
            "files": _inventory(folder),
        },
    )


def read(folder: Path) -> dict:
    plan = _open(folder)
    if plan["format"] != 2 or any(plan["origin"][k] != v for k, v in manifest.runtime().items()):
        raise ValueError("checkpoint needs the same converter and package versions")
    required = {"nodes.parquet", "rail.parquet", *(shard(i) for i in range(plan["parts"]))}
    if set(plan["files"]) not in (required, required | {"admins.parquet"}):
        raise ValueError("unexpected checkpoint inventory")
    return plan


LINKS = ("pieces", "branches")
RULES = "rules.parquet"


def save_part(folder: Path, plan: dict, part: int, source: Path, batch: Batch):
    """Keep only the extra context needed for cross-part turns and signs."""
    with records.Records(folder, part, LINKS) as rows:
        for segment, pieces in batch.pieces.items():
            for piece in pieces:
                rows.emit("pieces", segment, *piece[:-1], *piece.cars)
        for branch in batch.branches:
            rows.emit("branches", *branch)
    # Project the original nested values without re-inferring a schema from Python objects.
    with duckdb.connect(config={"threads": 1}) as con:
        con.execute(
            f"""COPY (SELECT id, source, tile, rank, prohibited_transitions, destinations
                FROM read_parquet(?, hive_partitioning=false)
                WHERE len(prohibited_transitions) > 0 OR len(destinations) > 0)
                TO {quote(folder / RULES)} (FORMAT parquet, COMPRESSION zstd)""",
            [literal(source)],
        )
    _seal(
        folder,
        {
            "checkpoint": plan["digest"],
            "part": part,
            "counts": batch.counts,
            "sources": batch.sources,
            "files": _inventory(folder),
        },
    )


def part_metadata(folder: Path, plan: dict, part: int) -> dict:
    """Validate the handoff before using any filenames in it."""
    meta = _open(folder)
    if meta["checkpoint"] != plan["digest"] or meta["part"] != part:
        raise ValueError(f"part {part} does not match the checkpoint")
    tables = {f"{name}.{part:04}.parquet" for name in records.LOCAL + records.REPORTS}
    expected = tables | {RULES} | {f"{name}.{part:04}.parquet" for name in LINKS}
    if set(meta["files"]) != expected:
        raise ValueError(f"unexpected inventory for part {part}")
    return meta


def read_part(folder, plan, part, out=None):
    """Verify an immutable part and optionally stage its files for final assembly."""
    meta = part_metadata(folder, plan, part)
    local = {f"{name}.{part:04}.parquet" for name in records.LOCAL}
    tables = local | {f"{name}.{part:04}.parquet" for name in records.REPORTS}
    for name in meta["files"]:
        if out and name in tables:
            digest = hashlib.sha256()
            with (folder / name).open("rb") as src, (out / name).open("xb") as dst:
                while block := src.read(1024 * 1024):
                    digest.update(block)
                    dst.write(block)
            if digest.hexdigest() != meta["files"][name]:
                raise ValueError(f"damaged checkpoint file {folder / name}")
        else:
            verify(folder, meta, name)
    if out is None:
        return

    batch = Batch(meta["counts"], {}, [], [], [], Counter(meta["sources"]))
    with duckdb.connect(config={"threads": 1}) as con:

        def rows(name, order):
            cur = con.execute(
                f"FROM read_parquet(?, hive_partitioning=false) ORDER BY {order}",
                [literal(folder / name)],
            )
            while chunk := cur.fetchmany(5000):
                yield from chunk

        for seg, way, start, end, lo, hi, fwd, rev in rows(f"pieces.{part:04}.parquet", "way_id"):
            batch.pieces.setdefault(seg, []).append(Piece(way, start, end, lo, hi, (fwd, rev)))
        for row in rows(f"branches.{part:04}.parquet", "way_id, node_id"):
            batch.branches.append(Branch(*row))
        for seg, source, _, _, turns, signs in rows(RULES, "tile, rank, id"):
            batch.transitions.extend((seg, source, r) for r in turns or [])
            batch.destinations.extend((seg, source, r) for r in signs or [])
    # Only local tables pass through staging unchanged. Reports are rewritten.
    return batch, {name: meta["files"][name] for name in local}
