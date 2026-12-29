"""Validate Overture-schema sources and turn them into files Valhalla's tile builder can use."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import tempfile
import time
import tomllib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import duckdb

from . import admins, checkpoint, inputs, manifest, records, roundabouts, source_checks
from .graph import Batch, Options, connect
from .inputs import SchemaError
from .rust import Rust
from .sql import literal, quote

PART = 100_000  # segments flattened by one process at a time
MAX_WAY_ID = records.MAX_WAY_ID  # Valhalla keeps way ids in 32 bits in places
# Node ids: a connector's is a hash of its id, from 1 to CONNECTOR_NODES. Vertices that become nodes
# count up from above that, 2**40 for each part. Both stay below 2**63, leaving Valhalla room above.
CONNECTOR_NODES = 2**62


def cores() -> int:
    """The cores this process may use, which taskset or a container can limit."""
    if hasattr(os, "process_cpu_count"):  # Python 3.13
        return os.process_cpu_count() or 1
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


class Laps:
    """Seconds each stage of a build took, to see where the time goes in a large one."""

    def __init__(self) -> None:
        self.seconds: dict[str, float] = {}
        self._last = time.monotonic()

    def __call__(self, stage: str) -> None:
        now = time.monotonic()
        self.seconds[stage] = round(now - self._last, 1)
        self._last = now


def _node_ids(con) -> None:
    """Define node_of(connector_id), a node id for each connector without numbering them all.

    Two connectors may hash the same. If any do, hash again with another seed.
    """
    for seed in range(100):
        # The hash's low bits are its weakest, so drop those. Another seed hashes another string.
        key = "c" if seed == 0 else f"c || '#{seed}'"
        con.execute(f"""CREATE OR REPLACE MACRO node_of(c) AS
                        (hash({key}) >> 2) % {CONNECTOR_NODES} + 1""")
        same = con.execute(
            """SELECT count(*) FROM (
                 SELECT node_of(c.connector_id) FROM (SELECT unnest(connectors) AS c FROM segments)
                 GROUP BY 1 HAVING min(c.connector_id) <> max(c.connector_id))"""
        ).fetchone()[0]
        if not same:
            return
    raise RuntimeError("connectors keep hashing to the same node id")


def _export(con, work: Path, found: set[str]) -> int:
    """Write segments to parquet files of PART rows each, with node ids for their connectors, and
    those `found` to be roundabouts marked.

    Returns the number of files.
    """
    con.execute("CREATE TABLE roundabouts AS SELECT unnest(?::VARCHAR[]) AS id", [sorted(found)])
    _node_ids(con)
    # Turn restrictions and signs need to find the ways of the segments they mention.
    con.execute(
        """CREATE TABLE referenced AS
           SELECT id FROM segments WHERE prohibited_transitions IS NOT NULL
           UNION SELECT unnest(flatten(list_transform(prohibited_transitions,
                        lambda p: list_transform(p.sequence, lambda s: s.segment_id)))) FROM segments
           UNION SELECT unnest(destinations).to_segment_id FROM segments"""
    )
    # Deduplicate matched points only. Repeated vertices must not duplicate a control,
    # but keeping every unmatched vertex in a global hash table wastes memory.
    con.execute(
        """CREATE TABLE placed AS
           SELECT id, list({'kind': kind, 'x': x, 'y': y, 'tags': tags, 'name': name}
                           ORDER BY kind, x, y) AS points
           FROM (SELECT DISTINCT id, kind, x, y, tags, name
                 FROM (SELECT id, round(ST_X(p.geom), 7) AS x, round(ST_Y(p.geom), 7) AS y
                       FROM (SELECT id, unnest(ST_Dump(ST_Points(geometry))) AS p FROM segments))
                 JOIN points USING (x, y))
           GROUP BY id"""
    )
    # Each part owns a contiguous range of source rows and IDs even when deleting
    # rail rows leaves a gap. Preserve that range when writing the worker inputs.
    occupied = {
        part for (part,) in con.execute(f"SELECT DISTINCT rowid // {PART} FROM segments").fetchall()
    }
    parts = max(occupied, default=-1) + 1
    query = f"""
              SELECT s.* EXCLUDE (geometry), ST_AsWKB(ST_Force2D(geometry))::BLOB AS wkb,
                     list_transform(connectors, lambda c: node_of(c.connector_id)) AS nodes, points,
                     s.id IN (SELECT id FROM referenced WHERE id IS NOT NULL) AS referenced,
                     s.id IN (SELECT id FROM roundabouts) AS roundabout,
                     s.id IN (SELECT id FROM short_tons) AS short_tons, {_TILE} AS tile,
                     s.rowid // {PART} AS part
              FROM segments s LEFT JOIN placed USING (id)"""
    # Partition in one pass. Flush around a row group instead of buffering many
    # entire parts per thread. DuckDB may rotate files or omit a rail-only part.
    con.execute("SET partitioned_write_flush_threshold = 10000")
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        con.execute(
            f"""COPY ({query}) TO {quote(tmp)} (FORMAT parquet, COMPRESSION zstd,
                ROW_GROUP_SIZE 10000, PARTITION_BY (part), WRITE_PARTITION_COLUMNS true)"""
        )
        for part in range(parts):
            paths = sorted((Path(tmp) / f"part={part}").glob("*.parquet"))
            if bool(paths) != (part in occupied):
                raise SchemaError(f"unexpected output for prepared part {part}")
            target = work / checkpoint.shard(part)
            if len(paths) == 1:
                paths[0].replace(target)
            else:
                source = (
                    "FROM read_parquet(?, hive_partitioning=false)" if paths else query + " LIMIT 0"
                )
                con.execute(
                    f"""COPY ({source}) TO {quote(target)}
                        (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 10000)""",
                    [[literal(path) for path in paths]] if paths else [],
                )
    return parts


# Valhalla's tile at its local level (0.25 degrees) where a segment begins, numbered as Valhalla does:
# by row from the south, then by column from the west.
_TILE = """coalesce(floor((ST_Y(ST_StartPoint(geometry)) + 90) / 0.25)::BIGINT * 1440
                     + floor((ST_X(ST_StartPoint(geometry)) + 180) / 0.25)::BIGINT, 0)"""


def _worker() -> Rust:
    try:
        return Rust.installed()
    except (OSError, ValueError) as exc:
        raise SchemaError(
            f"missing or incompatible conversion worker, reinstall overture-valhalla: {exc}"
        ) from exc


def _flatten_part(
    part: int, parts: int, work: Path, out: Path, options: Options, worker: Rust
) -> Batch:
    """Each part has its own range of way and node ids, so parts do not have to wait."""
    first_way = part * (MAX_WAY_ID // parts) + 1
    first_node = CONNECTOR_NODES + part * 2**40 + 1
    batch = worker(work / checkpoint.shard(part), out, part, first_way, first_node, options)
    if batch.counts["ways"] > MAX_WAY_ID // parts or first_way + batch.counts["ways"] > MAX_WAY_ID:
        raise SchemaError(f"part {part} ran out of way IDs")
    return batch


@contextmanager
def _staging(out: Path, scratch: Path | None, *, fresh=False):
    """Keep results on the output filesystem and let DuckDB spill to separate local storage."""
    out.parent.mkdir(parents=True, exist_ok=True)
    if scratch is not None:
        scratch.mkdir(parents=True, exist_ok=True)
    replacing = not fresh and out.is_dir()
    parent = out if replacing else out.parent
    with (
        tempfile.TemporaryDirectory(prefix=".overture-", dir=parent) as stage,
        tempfile.TemporaryDirectory(prefix=".overture-", dir=scratch or parent) as tmp,
    ):
        result, work = Path(stage) / "result", Path(tmp)
        with duckdb.connect(work / "work.duckdb") as con:
            yield con, work, result
        if replacing:
            _publish(result, out)
        else:
            # A concurrent writer may have populated this target since conversion began.
            result.rename(out)


def build(
    config_path: Path,
    out: Path,
    *,
    save: Path | None = None,
    scratch: Path | None = None,
    prepare_only: bool = False,
    export_map: bool = True,
) -> dict:
    """Validate sources and write tile builder input to `out`. Returns a summary."""
    config = tomllib.loads(config_path.read_text())
    sources = config.get("source", [])
    if not sources or any(
        not isinstance(s.get("name"), str) or not s["name"].strip() for s in sources
    ):
        raise SchemaError("need at least one [[source]], each with a name")
    if bad := {str(s.get("type", "segment")) for s in sources} - set(inputs.TYPES):
        raise SchemaError(
            f"unknown source type(s): {sorted(bad)}; choose from {', '.join(inputs.TYPES)}"
        )
    if not inputs.ranks(sources, "segment"):
        raise SchemaError("need at least one [[source]] of type 'segment'")
    # No default: a wrong guess gives plausible but wrong turn costs and directions.
    side = config.get("driving_side")
    if side not in ("right", "left"):
        raise SchemaError('set driving_side = "right" or "left"')
    infer = config.get("infer_roundabouts", False)
    if not isinstance(infer, bool):
        raise SchemaError("infer_roundabouts must be true or false")
    options = Options(
        side == "right",
        bool(config.get("cars_on_ferries", False)),
        bool(config.get("alternate_names", False)),
        infer,
    )

    if prepare_only and (
        save is not None
        or out.exists()
        or (scratch and scratch.resolve().is_relative_to(out.resolve()))
    ):
        raise SchemaError("prepare needs a new output directory separate from scratch")
    if save is not None and (
        save.exists()
        or save.resolve().is_relative_to(out.resolve())
        or out.resolve().is_relative_to(save.resolve())
    ):
        raise SchemaError("choose a new checkpoint directory separate from the output")
    if scratch and save and scratch.resolve().is_relative_to(save.resolve()):
        raise SchemaError("choose scratch space outside the checkpoint")
    with _staging(out, scratch, fresh=prepare_only) as (con, work, staged):
        return _build(
            config,
            sources,
            config_path,
            options,
            work,
            staged,
            con,
            staged if prepare_only else save,
            export_map,
        )


def _publish(staged: Path, out: Path):
    """Only replace a previous transform once conversion succeeds. Install its manifest last."""
    previous = out / "manifest.json"
    owned = {}
    if previous.exists():
        try:
            data = json.loads(previous.read_text())
            if data["format"] not in (1, 2, 3, records.FORMAT) or not isinstance(
                data["files"], dict
            ):
                raise ValueError
            owned = data["files"]
        except (ValueError, KeyError, TypeError) as exc:
            raise SchemaError(f"unrecognized manifest in {out}, choose a new output") from exc

    # Check every conflict before touching the old build. Never use a manifest key as a path.
    old = []
    for path in out.iterdir():
        table, _, suffix = path.name.partition(".")
        native = table in records.LOCAL + records.GLOBAL and "." in suffix
        if not (
            native
            and path.suffix in (".tsv", ".parquet")
            or path.name in ("admins.tsv", "admins.parquet", "way_map.parquet")
            or path.name in {f"{name}.parquet" for name in records.REPORTS}
        ):
            continue
        if (
            native
            and not suffix.rsplit(".", 1)[0].isdigit()
            or path.name not in owned
            or not path.is_file()
            or path.is_symlink()
            or manifest.digest(path) != owned[path.name]
        ):
            raise SchemaError(f"unmanaged or modified file {path}, choose a new output")
        old.append(path)
    previous.unlink(missing_ok=True)
    for path in old:
        path.unlink()
    for path in staged.iterdir():
        if path.name != "manifest.json":
            path.replace(out / path.name)
    (staged / "manifest.json").replace(out / "manifest.json")


def _build(
    config,
    sources,
    config_path: Path,
    options: Options,
    work: Path,
    out: Path,
    con,
    save: Path | None,
    export_map: bool,
) -> dict:
    base = config_path.parent
    lap = Laps()
    con.execute("INSTALL spatial; LOAD spatial; INSTALL httpfs; LOAD httpfs;")
    con.execute("SET s3_region = 'us-west-2'; SET enable_progress_bar = false")
    for statement in config.get("setup", []):  # e.g. attach a Postgres database
        con.execute(statement)

    inputs.read(con, sources, base)
    lap("read and check the sources")

    ranks = inputs.ranks(sources, "segment")
    access = {rank: source_checks.access(con, rank) for rank in ranks}
    lap("check source access rules")

    stats = inputs.combine(con, sources)
    lap("combine the sources")
    out.mkdir()
    area_sources = inputs.ranks(sources, "division_area")
    areas = admins.export(
        con, out, area_sources, inputs.ranks(sources, "division"), options.drive_on_right
    )
    admin_check = admins.coverage(con, out) if area_sources else None
    lap("countries and states")
    for i in range(len(sources)):
        con.execute(f"DROP TABLE IF EXISTS src_{i}")
    con.execute(
        "CREATE TABLE rail AS SELECT id, source, 'rail segment' FROM segments WHERE subtype = 'rail'"
    )
    con.execute("DELETE FROM segments WHERE subtype = 'rail'")
    found = roundabouts.find(con, options.drive_on_right) if options.roundabouts else set()
    lap("find roundabouts")
    if save and save != out:
        save.mkdir(parents=True)
    parts = _export(con, save or work, found)
    lap("give connectors node ids and place points")

    stats.update(
        {
            "segments found to be roundabouts": len(found),
            "countries and states": areas,
        }
    )
    origin = manifest.provenance(config_path, sources, options)
    for rank, report in access.items():
        origin["sources"][rank]["access"] = report
    plan = {
        "parts": parts,
        "stats": stats,
        "origin": origin,
    }
    if admin_check is not None:
        plan["admins"] = admin_check
    # Keep the collision-checked connector IDs when resolving turns on another host.
    con.execute(
        """CREATE TEMP TABLE turn_nodes AS
           WITH rules AS (SELECT unnest(prohibited_transitions) AS rule FROM segments),
                steps AS (SELECT unnest(rule.sequence).connector_id AS id FROM rules)
           SELECT DISTINCT id, node_of(id) AS node FROM steps"""
    )
    if save is not None:
        checkpoint.save(save, con, out / "admins.parquet", plan)
        lap("save checkpoint")
        if save == out:
            return {"parts": parts, "seconds": lap.seconds}
    for table in ("segments", "placed", "points", "referenced", "roundabouts", "short_tons"):
        con.execute(f"DROP TABLE {table}")
    return _finish(con, save or work, out, plan, lap, export_map=export_map)


def _convert(folder, plan, cache, part, *, worker: Rust):
    target = cache / f"{part:04}"
    if target.exists():
        checkpoint.read_part(target, plan, part)
        return
    source = checkpoint.shard(part)
    checkpoint.verify(folder, plan, source)
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".part-{part}-", dir=cache) as tmp:
        staged = Path(tmp) / "part"
        staged.mkdir()
        batch = _flatten_part(
            part, plan["parts"], folder, staged, Options(**plan["origin"]["options"]), worker
        )
        with duckdb.connect(config={"threads": 1}) as con:
            checkpoint.check_tables(con, staged, [batch], first=part, parts=plan["parts"])
        checkpoint.save_part(staged, plan, part, batch, worker.producer)
        checkpoint.part_metadata(staged, plan, part)
        # Two attempts can finish simultaneously. Keep the first complete result.
        try:
            staged.rename(target)
        except OSError:
            if not target.is_dir():
                raise
            checkpoint.read_part(target, plan, part)


def _overlap(a, b):
    a, b = a.resolve(), b.resolve()
    return a.is_relative_to(b) or b.is_relative_to(a)


def convert_part(folder: Path, part: int, cache: Path, *, plan_id: str | None = None) -> dict:
    """Run one worker with only the plan, marker and selected input file available."""
    if _overlap(cache, folder):
        raise SchemaError("choose a parts directory separate from the checkpoint")
    try:
        plan = checkpoint.read(folder, plan_id)
        if type(part) is not int or not 0 <= part < plan["parts"]:
            raise ValueError(f"part {part} outside plan of {plan['parts']} parts")
        _convert(folder, plan, cache, part, worker=_worker())
        return checkpoint.part_metadata(cache / f"{part:04}", plan, part)
    except (ValueError, KeyError, OSError, TypeError, duckdb.Error) as exc:
        raise SchemaError(f"cannot convert part {part}: {exc}") from exc


def resume(
    folder: Path,
    out: Path,
    *,
    scratch: Path | None = None,
    cache: Path | None = None,
    export_map: bool = True,
) -> dict:
    """Resume locally, converting any parts missing from the cache."""
    stage = partial(_reuse, folder, cache) if cache else None
    return _restore(folder, out, scratch=scratch, cache=cache, export_map=export_map, stage=stage)


def _load_turn_nodes(con, folder):
    con.execute(
        "CREATE TEMP TABLE turn_nodes AS FROM read_parquet(?, hive_partitioning=false)",
        [literal(folder / "nodes.parquet")],
    )


def resolve_parts(folder: Path, out: Path, plan: dict, ready: dict) -> dict:
    """Resolve only the linking tables. No worker road geometry is required."""
    with duckdb.connect(
        folder / "resolve.duckdb", config={"threads": 1, "memory_limit": "256MB"}
    ) as con:
        _load_turn_nodes(con, folder)
        checkpoint.check_schemas(con, out, records.LINKS, range(plan["parts"]))
        connect(con, plan["parts"], out)
    return checkpoint.save_resolution(out, plan, ready)


def _restore(folder, out, *, scratch, export_map, stage, cache=None, plan_id=None, resolved=False):
    """Restore global tables and give the selected part source private output staging."""
    lap = Laps()
    if out.exists() or out.resolve().is_relative_to(folder.resolve()):
        raise SchemaError("resume needs a new output directory outside the checkpoint")
    if cache and (_overlap(cache, folder) or _overlap(cache, out)):
        raise SchemaError("choose a parts directory separate from the checkpoint and output")
    if scratch and any(
        scratch.resolve().is_relative_to(p.resolve()) for p in (folder, out, cache) if p
    ):
        raise SchemaError("choose scratch space outside checkpoint, parts and output")
    try:
        plan = checkpoint.read(folder, plan_id)
        for name in plan["files"]:
            if resolved and name == "nodes.parquet":
                continue
            if stage is None or not name.startswith("segments."):
                checkpoint.verify(folder, plan, name)
        with _staging(out, scratch, fresh=True) as (con, _, staged):
            staged.mkdir()
            # Resume runs without the original setup SQL. Let the coordinator spill
            # larger joins and sorts into its private scratch directory.
            con.execute("SET memory_limit = '256MB'")
            con.execute("SET threads = 1")
            if "admins.parquet" in plan["files"]:
                shutil.copyfile(folder / "admins.parquet", staged / "admins.parquet")
            con.execute(
                "CREATE TABLE rail AS FROM read_parquet(?, hive_partitioning=false)",
                [literal(folder / "rail.parquet")],
            )
            if not resolved:
                _load_turn_nodes(con, folder)
            lap("load checkpoint")
            return _finish(
                con,
                folder,
                staged,
                plan,
                lap,
                stage=stage,
                export_map=export_map,
                resolved=resolved,
            )
    except (ValueError, KeyError, TypeError, FileNotFoundError, duckdb.Error) as exc:
        raise SchemaError(f"cannot resume {folder}: {exc}") from exc


def _run(job, pending):
    if len(pending) <= 1:
        return [job(i) for i in pending]
    # Conversion runs in native subprocesses. Threads only launch them and verify the results.
    with ThreadPoolExecutor(min(len(pending), cores())) as pool:
        return list(pool.map(job, pending))


def _reuse(folder, cache, plan, out):
    # Reject a mixed or damaged cache before adding new results.
    ready = {}
    for i in range(plan["parts"]):
        result = cache / f"{i:04}"
        if result.exists():
            ready[i] = checkpoint.read_part(result, plan, i, out)
    pending = [i for i in range(plan["parts"]) if i not in ready]
    if pending:
        _run(partial(_convert, folder, plan, cache, worker=_worker()), pending)
    for i in pending:
        ready[i] = checkpoint.read_part(cache / f"{i:04}", plan, i, out)
    return ready


def _finish(con, work, out, plan, lap, *, export_map, stage=None, resolved=False):
    # The tile header is uint64. Keep the ID exactly representable in JSON clients.
    build_id = (1 << 52) | secrets.randbits(52)
    parts, stats, origin = plan["parts"], plan["stats"], plan["origin"]
    verified = {}
    workers = []
    if stage is not None:
        ready = stage(plan, out)
        lap("stage verified parts")
        batches = []
        # Completion order must not affect the signs or pieces of a restriction.
        for i in range(parts):
            meta = ready.pop(i)
            if meta["producer"] not in workers:
                workers.append(meta["producer"])
            batches.append(Batch(meta["counts"], Counter(meta["sources"])))
            # Only local tables pass through staging unchanged. Reports are rewritten.
            for table in records.LOCAL:
                name = f"{table}.{i:04}.parquet"
                verified[name] = meta["files"][name]
        checkpoint.check_tables(con, out, batches, resolved=resolved)
    elif parts:
        worker = _worker()
        job = partial(
            _flatten_part,
            worker=worker,
            parts=parts,
            work=work,
            out=out,
            options=Options(**origin["options"]),
        )
        try:
            batches = _run(job, range(parts))
            checkpoint.check_tables(con, out, batches)
        except (OSError, ValueError, duckdb.Error) as exc:
            raise SchemaError(f"Rust conversion failed: {exc}") from exc
        workers.append(worker.producer)
    else:
        batches = []
    counts = {k: sum(b.counts[k] for b in batches) for k in batches[0].counts} if batches else {}
    # After source replacement each segment belongs to exactly one batch.
    totals = Counter()
    for batch in batches:
        totals.update(batch.sources)
    rows = sorted(totals.items())
    lap("make ways and nodes")
    con.execute("SET threads = 1")
    if resolved:
        for table, key in (("restrictions", "turn restrictions"), ("signs", "signs")):
            counts[key] = con.execute(
                "SELECT count(*) FROM read_parquet(?, hive_partitioning=false)",
                [literal(out / f"{table}.{parts:04}.parquet")],
            ).fetchone()[0]
    else:
        counts |= connect(con, parts, out)
    lap("turn restrictions and signs")

    # Internal files carry their own keys. Never infer columns from e.g. a part=1 folder.
    # Read the planned parts only. The resolver contributes one additional part per report.
    # Workers emit increasing way IDs in disjoint ranges. Stream their files in
    # numeric part order, even if a source setup disabled insertion order.
    con.execute("SET preserve_insertion_order = true")

    def report(name, query, paths):
        con.execute(
            f"""COPY ({query}) TO {quote(out / f"{name}.parquet")}
                (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {records.GROUP},
                 KV_METADATA {{ov_build_id: '{build_id}'}})""",
            [[literal(path) for path in paths]] if paths else [],
        )

    source = "FROM read_parquet(?, hive_partitioning=false)"
    if export_map:
        ways = [out / f"ways.{i:04}.parquet" for i in range(parts)]
        if ways:
            report("way_map", f"SELECT {records.MAPPING} {source}", ways)
        else:
            con.execute(f"CREATE TEMP TABLE empty_way_map ({records.SCHEMAS['way_map']})")
            report("way_map", "FROM empty_way_map", [])

    def diagnostics(name):
        paths = [out / f"{name}.{i:04}.parquet" for i in range(parts + 1)]
        if name == "skipped":
            report(name, source + " UNION ALL FROM rail", paths)
            count = "count(DISTINCT segment_id)"
        else:
            # Workers already deduplicate per segment. Only the resolver can assign
            # the same reason to multiple ways of a segment. Keep that sort small.
            exits = f"""SELECT DISTINCT * FROM read_parquet(
                {quote(literal(paths[-1]))}, hive_partitioning=false) ORDER BY ALL"""
            query = f"{source} UNION ALL ({exits})" if parts else exits
            report(name, query, paths[:-1])
            count = "count(*)"
        for path in paths:
            path.unlink()
        return con.execute(
            f"""SELECT reason, {count} FROM read_parquet(?, hive_partitioning=false)
                GROUP BY ALL ORDER BY 2 DESC, 1""",
            [literal(out / f"{name}.parquet")],
        ).fetchall()

    skipped = diagnostics("skipped")
    inferences = diagnostics("inferences")
    lap("way map and report")
    stats.update(counts)
    coverage = {
        "segments_by_source": dict(rows),
        "skipped_by_reason": dict(skipped),
        "inferences_by_reason": dict(inferences),
        "counts": stats,
    }
    if "admins" in plan:
        coverage["admins"] = plan["admins"]
    manifest.write(out, build_id, origin, coverage, verified, workers)
    lap("build manifest")
    return {
        "rows": rows,
        "skipped": skipped,
        "inferences": inferences,
        "infer_roundabouts": origin["options"]["roundabouts"],
        **stats,
        "seconds": lap.seconds,
    }
