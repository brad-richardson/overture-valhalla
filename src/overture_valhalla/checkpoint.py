"""Verified handoffs between preparation, independent conversion and global resolution."""

import hashlib
import json
import shutil
from pathlib import Path

import duckdb

from . import manifest, records
from .graph import Batch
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
    data = json.loads(raw)
    if (
        not isinstance(data, dict)
        or data.get("format") != records.FORMAT
        or type(data.get("routing_rules")) is not int
        or data["routing_rules"] != records.ROUTING_RULES
    ):
        raise ValueError(f"incompatible checkpoint format or routing rules in {folder}")
    return {**data, "digest": digest}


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
    con.execute(
        "COPY turn_nodes TO ? (FORMAT parquet, COMPRESSION zstd)", [str(folder / "nodes.parquet")]
    )
    _seal(
        folder,
        {
            "format": records.FORMAT,
            "routing_rules": records.ROUTING_RULES,
            **plan,
            "files": _inventory(folder),
        },
    )


def read(folder: Path, expected: str | None = None) -> dict:
    plan = _open(folder)
    if expected is not None and plan["digest"] != expected:
        raise ValueError("plan ID does not match the checkpoint")
    if any(plan["origin"][k] != v for k, v in manifest.runtime().items()):
        raise ValueError("checkpoint needs the same converter and package versions")
    required = {"nodes.parquet", "rail.parquet", *(shard(i) for i in range(plan["parts"]))}
    if set(plan["files"]) not in (required, required | {"admins.parquet"}):
        raise ValueError("unexpected checkpoint inventory")
    return plan


def write_rules(source: Path, target: Path):
    # Project the original nested values without re-inferring a schema from Python objects.
    with duckdb.connect(config={"threads": 1}) as con:
        con.execute(
            f"""COPY (SELECT part, id, source, tile, rank, prohibited_transitions, destinations
                FROM read_parquet(?, hive_partitioning=false)
                WHERE len(prohibited_transitions) > 0 OR len(destinations) > 0)
                TO {quote(target)} (FORMAT parquet, COMPRESSION zstd)""",
            [literal(source)],
        )


def save_part(folder: Path, plan: dict, part: int, batch: Batch, *, producer=None):
    """Keep only the extra context needed for cross-part turns and signs."""
    _seal(
        folder,
        {
            "format": records.FORMAT,
            "routing_rules": records.ROUTING_RULES,
            "producer": producer or manifest.producer(plan["origin"]),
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
    if (
        meta["checkpoint"] != plan["digest"]
        or type(meta["part"]) is not int
        or meta["part"] != part
    ):
        raise ValueError(f"part {part} does not match the checkpoint")
    producer = meta.get("producer")
    if (
        not isinstance(producer, dict)
        or set(producer) != {"name", "version"}
        or not all(isinstance(v, str) and v.strip() for v in producer.values())
    ):
        raise ValueError(f"invalid producer for part {part}")
    tables = records.LOCAL + records.REPORTS + records.LINKS + ("rules",)
    expected = {f"{name}.{part:04}.parquet" for name in tables}
    if set(meta["files"]) != expected:
        raise ValueError(f"unexpected inventory for part {part}")
    return meta


def read_part(folder, plan, part, out=None):
    """Verify an immutable part and optionally stage its files for final assembly."""
    meta = part_metadata(folder, plan, part)
    copy_part(folder, meta, out)
    return meta


def copy_part(folder, meta, out):
    """Hash local files while copying, or check in place when verifying a retry."""
    for name in meta["files"]:
        if out:
            digest = hashlib.sha256()
            with (folder / name).open("rb") as src, (out / name).open("xb") as dst:
                while block := src.read(1024 * 1024):
                    digest.update(block)
                    dst.write(block)
            if digest.hexdigest() != meta["files"][name]:
                raise ValueError(f"damaged checkpoint file {folder / name}")
        else:
            verify(folder, meta, name)


def select_parts(plan, receipts, locate):
    """Check every selected receipt before transferring any worker Parquet files."""
    ready = {}
    for index, digest in receipts:
        if type(index) is not int or not 0 <= index < plan["parts"] or index in ready:
            raise ValueError(f"duplicate or unexpected part {index}")
        if not isinstance(digest, str) or not digest:
            raise ValueError(f"invalid receipt for part {index}")
        meta = part_metadata(locate(index, digest), plan, index)
        if meta["digest"] != digest:
            raise ValueError(f"receipt does not match part {index}")
        ready[index] = meta
    missing = set(range(plan["parts"])) - ready.keys()
    if missing:
        raise ValueError(f"missing parts {sorted(missing)}")
    return ready


def save_resolution(folder, plan, ready):
    """Pin the exact worker results used to resolve cross-part turns and signs."""
    _seal(
        folder,
        {
            "format": records.FORMAT,
            "routing_rules": records.ROUTING_RULES,
            "checkpoint": plan["digest"],
            "receipts": [ready[i]["digest"] for i in range(plan["parts"])],
            "files": _inventory(folder),
        },
    )
    return read_resolution(folder)


def read_resolution(folder):
    data = _open(folder)
    if not isinstance(data.get("receipts"), list) or not data.get("checkpoint"):
        raise ValueError("invalid resolution reference")
    index = len(data["receipts"])
    expected = {f"{name}.{index:04}.parquet" for name in records.GLOBAL + records.REPORTS}
    if not isinstance(data.get("files"), dict) or set(data["files"]) != expected:
        raise ValueError("unexpected resolution inventory")
    return data


def check_schemas(con, out, tables, indices):
    """A valid digest alone cannot catch a worker emitting obsolete or reordered columns."""
    for name in tables:
        con.execute(f"CREATE OR REPLACE TEMP TABLE expected ({records.SCHEMAS[name]})")
        expected = con.execute("DESCRIBE expected").fetchall()
        for part in indices:
            path = out / f"{name}.{part:04}.parquet"
            actual = con.execute(
                "DESCRIBE FROM read_parquet(?, hive_partitioning=false)", [literal(path)]
            ).fetchall()
            if [row[:2] for row in actual] != [row[:2] for row in expected]:
                raise ValueError(f"incompatible schema for {path.name}")


def check_tables(con, out, batches, *, resolved=False, first=0, parts=None):
    parts = parts or len(batches)
    if resolved:
        check_schemas(con, out, records.GLOBAL + records.REPORTS, [parts])
    if not batches:
        return
    tables = records.LOCAL + records.REPORTS
    check_schemas(
        con, out, tables if resolved else tables + records.LINKS, range(first, first + len(batches))
    )
    # The optional map streams in file order and inline readers prune by these ranges.
    width = records.MAX_WAY_ID // parts
    for part, batch in enumerate(batches, first):
        path = out / f"ways.{part:04}.parquet"
        count, wrong = con.execute(
            """SELECT count(*), count(*) FILTER (
                   way_id IS DISTINCT FROM ? + file_row_number OR way_id >= ?
                   OR coalesce(segment_id, '') = '' OR coalesce(source, '') = ''
                   OR from_frac IS NULL OR to_frac IS NULL OR from_frac NOT BETWEEN 0 AND 1
                   OR to_frac NOT BETWEEN from_frac AND 1)
               FROM read_parquet(?, hive_partitioning=false, file_row_number=true)""",
            [1 + part * width, records.MAX_WAY_ID, literal(path)],
        ).fetchone()
        if wrong or count > width or count != batch.counts["ways"]:
            raise ValueError(f"incompatible way IDs or attribution for {path.name}")
