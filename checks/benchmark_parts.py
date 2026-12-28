"""Compare single-host and independent conversion of the same public Overture checkpoint."""

import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from itertools import pairwise
from pathlib import Path
from threading import Event, Thread

import duckdb
import release

from overture_valhalla import checkpoint, compare, loader, manifest, runtime
from overture_valhalla.pipeline import Local
from overture_valhalla.releases import pick
from overture_valhalla.sql import literal

ROOT = Path("build/benchmark")
PLAN, RESULTS = ROOT / "plan", ROOT / "results"
WORKERS = 3


def fingerprint(folder):
    """Compare typed rows, including duplicates, independently of compression or fresh build IDs."""
    info = json.loads((folder / "manifest.json").read_text())
    tables = {}
    with duckdb.connect() as con, tempfile.TemporaryDirectory() as tmp:
        for name in info["files"]:
            path = Path(tmp) / "rows.csv"
            source = literal(folder / name)
            schema = con.execute(
                "DESCRIBE FROM read_parquet(?, hive_partitioning=false)", [source]
            ).fetchall()
            con.execute(
                """COPY (FROM read_parquet(?, hive_partitioning=false) ORDER BY ALL)
                   TO ? (FORMAT CSV, FORCE_QUOTE *)""",
                [source, str(path)],
            )
            tables[name] = [manifest.digest(path), [list(row[:2]) for row in schema]]
            path.unlink()
    return {"coverage": info["coverage"], "tables": tables}


def size(path):
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def credit(folder):
    shutil.copyfile(release.HERE.parent / "docs/licenses.md", folder / "licenses.md")


@contextmanager
def peak_disk(folder):
    """Sample apparent bytes in a changing scratch directory, including hidden staging."""
    done = Event()
    result = {"peak": 0}

    def sample():
        while True:
            try:
                result["peak"] = max(result["peak"], size(folder))
            except FileNotFoundError:
                pass  # A temporary file disappeared during the walk.
            if done.wait(0.25):
                return

    thread = Thread(target=sample)
    thread.start()
    try:
        yield result
    finally:
        done.set()
        thread.join()


# Exclusive intervals ending at each marker. Stock TIMING lines print whole
# seconds, so use their UTC timestamps instead. Do not add nested timers.
STAGES = {
    "[OV] writer": "Configuration",
    "[OV] diagnostics": "Parquet verification and native writer",
    "[OV] valhalla": "Diagnostics and admin database",
    "graphbuilder.cc::BuildEdges": "Edge construction and sorting",
    "graphbuilder.cc::Build": "Local tiles and classification",
    "graphenhancer.cc::Enhance": "Graph enhancement",
    "hierarchybuilder.cc::Build": "Hierarchy and intervening stages",
    "shortcutbuilder.cc::Build": "Shortcuts",
    "restrictionbuilder.cc::Build": "Restrictions and elevation",
    "graphvalidator.cc::Validate": "Validation and binning",
    "[OV] finalize": "Valhalla cleanup and exit",
    "[OV] complete": "Graph finalization",
}


def stage_times(log):
    """Require every boundary once, in order, so a changed log cannot mislabel work."""
    marks = []
    for line in log.splitlines():
        if " [OV] " in line:
            marker = line[line.index("[OV]") :]
        elif " [TIMING] " in line:
            marker = line.split(" [TIMING] ", 1)[1].split()[0].rsplit("/", 1)[-1]
            if marker not in STAGES:
                continue
        else:
            continue
        marks.append((marker, datetime.fromisoformat(line[:26])))
    if [key for key, _ in marks] != ["[OV] start", *STAGES]:
        raise ValueError(f"Unexpected native timing markers: {[key for key, _ in marks]}")
    times = {
        STAGES[key]: (end - start).total_seconds() for (_, start), (key, end) in pairwise(marks)
    }
    if min(times.values()) < 0:
        raise ValueError("Native stage clock moved backwards")
    return times


def timing_table(before, after):
    rows = ["| Native stage | One host | Three conversion jobs |", "|---|---:|---:|"]
    for stage, seconds in before["stages"].items():
        rows.append(f"| {stage} | {seconds:.2f} s | {after['stages'][stage]:.2f} s |")
    return "\n".join(rows)


def native(out, area):
    """Keep tiles private to the job. Transfer only per-trip fingerprints."""
    runtime.build_image()
    runtime._docker("pull", runtime.STOCK)
    trips = compare.read_trips(release.HERE / "trips" / f"{area}.csv")
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        tiles = Path(tmp)
        # Read the writer container's peak before Docker removes its cgroup.
        make = [
            "--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tiles",
            "-e", "TIMEZONES=0", "-e", "OV_TIMINGS=1", "-e", f"EXPECTED_VALHALLA_VERSION={runtime.VERSION}",
            "-v", f"{out.resolve()}:/load:ro", "--entrypoint", "bash", runtime.BUILDER,
            "-ec", "build_tiles.sh 2>&1; cat /sys/fs/cgroup/memory.peak > /tiles/peak",
        ]  # fmt: skip

        def built(log):
            nonlocal builder_seconds, output
            builder_seconds = time.monotonic() - start
            output = log

        builder_seconds, output = 0.0, ""
        start = time.monotonic()
        with (
            peak_disk(tiles) as disk,
            runtime._service(f"ov-bench-{uuid.uuid4().hex}", make, tiles, on_built=built) as call,
        ):
            seconds = time.monotonic() - start
            made = compare.travel(call, out, trips)
        if not any(made.values()):
            raise ValueError("No trips routed")
        report = json.loads((tiles / "graph/manifest.json").read_text())["tiles"]
        stages = stage_times(output)
        return {
            "stages": {
                "Builder container overhead": builder_seconds - sum(stages.values()),
                **stages,
                "Stock service startup": seconds - builder_seconds,
            },
            "version": runtime.VERSION,
            "seconds": seconds,
            "memory": int((tiles / "peak").read_text()),
            "disk": max(disk["peak"], size(tiles)),
            "tiles": size(tiles / "graph"),
            "rejected": sorted(
                report["rejected_times"], key=lambda row: json.dumps(row, sort_keys=True)
            ),
            "trips": {
                key: hashlib.sha256(json.dumps(trip).encode()).hexdigest() if trip else None
                for key, trip in made.items()
            },
        }


def compare_routes(before, after):
    for key in ("version", "rejected"):
        if before[key] != after[key]:
            raise ValueError(f"Different native {key}")
    a, b = before["trips"], after["trips"]
    changed = sorted(k for k in a.keys() | b.keys() if k not in a or k not in b or a[k] != b[k])
    if changed:
        raise ValueError(f"{len(changed)} changed trips, including {changed[:5]}")


def prepare(config, version, area):
    start = time.monotonic()
    with peak_disk(ROOT) as disk:
        n = loader.build(config, PLAN, prepare_only=True)["parts"]
    prepared = time.monotonic()
    if n < WORKERS:
        raise ValueError(f"{area} has only {n} parts, reduce the benchmark worker count")
    control = ROOT / "control"
    loader.resume(PLAN, control)
    local = time.monotonic() - prepared
    expected = fingerprint(control)
    routed = native(control, area)
    sizes = [(PLAN / checkpoint.shard(i)).stat().st_size for i in range(n)]
    for i in range(WORKERS):
        inputs = ROOT / f"input-{i}"
        inputs.mkdir()
        credit(inputs)
        for name in ("plan.json", "complete"):
            shutil.copyfile(PLAN / name, inputs / name)
        for part in range(i, n, WORKERS):
            path = PLAN / checkpoint.shard(part)
            path.rename(inputs / path.name)
    credit(PLAN)
    reference = {
        "area": area,
        "release": version,
        "cores": loader.cores(),
        "parts": n,
        "prepare": prepared - start,
        "prep_peak": disk["peak"],
        "local": local,
        "sizes": sizes,
        "input_bytes": sum(size(ROOT / f"input-{i}") for i in range(WORKERS)),
        "expected": expected,
        "native": routed,
        "start": time.time(),
    }
    (PLAN / "reference.json").write_text(json.dumps(reference))


def convert(job, plan_id, index):
    start = time.monotonic()
    receipt = job.convert(plan_id, index)
    return {"receipt": receipt, "seconds": time.monotonic() - start}


def worker(i):
    source = ROOT / f"input-{i}"
    start = time.monotonic()
    plan = checkpoint.read(source)
    parts = range(i, plan["parts"], WORKERS)
    task = partial(convert, Local(source, RESULTS), plan["digest"])
    results = loader._run(task, parts)
    seconds = time.monotonic() - start
    retry = task(i)
    if retry["receipt"] != results[0]["receipt"]:
        raise ValueError("Retry changed a completed receipt")
    (RESULTS / f"time-{i}.json").write_text(
        json.dumps(
            {
                "seconds": seconds,
                "results": results,
                "retry": retry["seconds"],
            }
        )
    )
    credit(RESULTS)
    (RESULTS / "licenses.md").rename(RESULTS / f"licenses-{i}.md")
    print(f"Worker {i} converted {len(parts)} parts on {loader.cores()} CPUs in {seconds:.2f} s")


def assemble():
    reference = json.loads((PLAN / "reference.json").read_text())
    jobs = [json.loads((RESULTS / f"time-{i}.json").read_text()) for i in range(WORKERS)]
    parts = [row for job in jobs for row in job["results"]]
    receipts = [tuple(row["receipt"]) for row in parts]
    start = time.monotonic()
    out = ROOT / "assembled"
    Local(PLAN, RESULTS).assemble(checkpoint.read(PLAN)["digest"], receipts, out)
    assembly = time.monotonic() - start
    elapsed = time.time() - reference["start"]
    actual = fingerprint(out)
    if actual != reference["expected"]:
        expected = reference["expected"]["tables"]
        changed = [
            k
            for k in expected.keys() | actual["tables"].keys()
            if expected.get(k) != actual["tables"].get(k)
        ]
        raise ValueError(f"Different coverage or table contents. Changed tables {changed}")
    before = reference["native"]
    after = native(out, reference["area"])
    compare_routes(before, after)
    trips = after["trips"]
    prep = reference["prepare"]
    sizes = reference["sizes"]
    costs = [r["seconds"] for r in parts]
    durations = ", ".join(f"{job['seconds']:.2f}" for job in jobs)
    retries = ", ".join(f"{job['retry']:.3f}" for job in jobs)
    print(f"""## {reference["area"].title()} on Overture {reference["release"]}, Valhalla {after["version"]}

All {len(actual["tables"])} tables and coverage counts matched across {reference["parts"]} parts and {actual["coverage"]["counts"]["ways"]:,} ways.
All {len(trips)} trip results matched ({sum(bool(v) for v in trips.values())} routed), including time, distance, geometry and segment IDs. Rejected time rules matched ({len(after["rejected"])}).

| Stage | One host | Three conversion jobs |
|---|---:|---:|
| Shared preparation ({reference["cores"]} CPUs) | {prep:.2f} s | {prep:.2f} s |
| Checkpoint through assembly | {reference["local"]:.2f} s | {elapsed:.2f} s |
| Native build and service startup | {before["seconds"]:.2f} s | {after["seconds"]:.2f} s |
| Total to ready service | {prep + reference["local"] + before["seconds"]:.2f} s | {prep + elapsed + after["seconds"]:.2f} s |
| Writer cgroup peak memory | {before["memory"] / 1e6:.1f} MB | {after["memory"] / 1e6:.1f} MB |
| Sampled tile directory peak | {before["disk"] / 1e6:.1f} MB | {after["disk"] / 1e6:.1f} MB |
| Final graph | {before["tiles"] / 1e6:.1f} MB | {after["tiles"] / 1e6:.1f} MB |

{timing_table(before, after)}

Native intervals divide the build and startup total above. Both columns build tiles on one host.

Preparation directory peak sampled at {reference["prep_peak"] / 1e6:.1f} MB.
Parts ranged from {min(sizes) / 1e6:.2f} to {max(sizes) / 1e6:.2f} MB and {min(costs):.2f} to {max(costs):.2f} s.
Conversion jobs took {durations} s. Verified local retries took {retries} s.
Final assembly took {assembly:.2f} s. Worker inputs totaled {reference["input_bytes"] / 1e6:.2f} MB and results {size(RESULTS) / 1e6:.2f} MB before transport.

Distributed elapsed includes setup, transfers, retries and queueing. Excludes source download, validation, image builds and routing requests. Time zones disabled.

© [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), [Overture Maps Foundation](https://overturemaps.org).""")


if __name__ == "__main__":
    if sys.argv[1] == "prepare":
        area = sys.argv[2] if len(sys.argv) > 2 else "london"
        if area not in ("london", "massachusetts"):
            raise SystemExit("Choose london or massachusetts")
        version = pick()
        prepare(release.write_config(release.fetch(version, area), area), version, area)
    elif sys.argv[1] == "worker":
        worker(int(sys.argv[2]))
    else:
        assemble()
