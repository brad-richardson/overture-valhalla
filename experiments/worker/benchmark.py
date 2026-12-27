"""Differential test and local Linux benchmark for the standalone worker."""

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
from ov_worker import convert_part, executable

from overture_valhalla import checkpoint, compare, loader, runtime

PYTHON = [
    sys.executable,
    "-c",
    (
        "import sys; from pathlib import Path; from overture_valhalla.loader import convert_part; "
        "convert_part(Path(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3]))"
    ),
]


def check(left, right, *, assembled=False):
    """Compare typed multisets. Equal counts and one empty multiset difference suffice."""
    name = "manifest.json" if assembled else "plan.json"
    a, b = (json.loads((folder / name).read_text()) for folder in (left, right))
    fields = (
        ("coverage", "sources", "options")
        if assembled
        else ("part", "checkpoint", "counts", "sources")
    )
    for field in ("format", "routing_rules", *fields):
        if a[field] != b[field]:
            raise ValueError(f"{right}: different {field}")
    if a["files"].keys() != b["files"].keys():
        raise ValueError(f"{right}: different inventory")

    total = 0
    with duckdb.connect(config={"threads": 2}) as con:
        for file in sorted(a["files"]):
            tables = [str(folder / file) for folder in (left, right)]
            read = "read_parquet(?, hive_partitioning=false)"
            x, y = (con.execute(f"DESCRIBE FROM {read}", [path]).fetchall() for path in tables)
            if x != y:
                raise ValueError(f"{right / file}: schema differs")
            rows, other, diff = con.execute(
                f"""WITH a AS (FROM {read}), b AS (FROM {read})
                    SELECT (SELECT count(*) FROM a), (SELECT count(*) FROM b),
                           (SELECT count(*) FROM (FROM a EXCEPT ALL FROM b))""",
                tables,
            ).fetchone()
            if rows != other or diff:
                raise ValueError(f"{right / file}: {rows} vs {other} rows, {diff} missing")
            total += rows
    return total


def parquet_bytes(folder):
    return sum(p.stat().st_size for p in folder.rglob("*.parquet"))


def serial(plan, parts, cache, command):
    cpu = min(os.sched_getaffinity(0))
    rss = cache.with_suffix(".rss")
    peak = 0
    start = time.monotonic()
    for i in range(parts):
        subprocess.run(
            [
                "taskset",
                "-c",
                str(cpu),
                "/usr/bin/time",
                "-o",
                rss,
                "-f",
                "%M",
                *command,
                plan,
                str(i),
                cache,
            ],
            check=True,
        )
        peak = max(peak, int(rss.read_text()))
    print(
        cache.name,
        "serial seconds",
        time.monotonic() - start,
        "peak KiB",
        peak,
        "Parquet bytes",
        parquet_bytes(cache),
        flush=True,
    )


def parallel(plan, out, *, rust):
    start = time.monotonic()
    if rust:
        cache = out.parent / "parallel"
        prepared = checkpoint.read(plan)
        parts = prepared["parts"]

        def one(i):
            convert_part(plan, i, cache)

        with ThreadPoolExecutor(loader.cores()) as pool:
            list(pool.map(one, range(parts)))
        # Resume fills gaps with Python workers. Never count those as Rust.
        for i in range(parts):
            receipt = checkpoint.part_metadata(cache / f"{i:04}", prepared, i)
            if receipt["producer"]["name"] != "rust":
                raise ValueError(f"expected a Rust receipt for part {i}")
        loader.resume(plan, out, cache=cache)
    else:
        loader.resume(plan, out)
    print(
        out.name,
        "transform seconds",
        time.monotonic() - start,
        "Parquet bytes",
        parquet_bytes(out),
        flush=True,
    )
    data = json.loads((out / "manifest.json").read_text())
    if [p["name"] for p in data["workers"]] != ["rust" if rust else "python"]:
        raise ValueError(f"{out}: unexpected worker provenance")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("--trips", type=Path, help="also build tiles and replay a trip CSV")
    args = parser.parse_args()
    parts = checkpoint.read(args.plan)["parts"]
    args.work.mkdir()
    py, rs = args.work / "python", args.work / "rust"
    serial(args.plan, parts, py, PYTHON)
    serial(args.plan, parts, rs, [executable()])
    print("worker rows", sum(check(py / f"{i:04}", rs / f"{i:04}") for i in range(parts)))
    baseline, experiment = args.work / "py-out", args.work / "rs-out"
    parallel(args.plan, baseline, rust=False)
    parallel(args.plan, experiment, rust=True)
    print("assembled rows", check(baseline, experiment, assembled=True))
    if args.trips:
        runtime.build_image()
        trips = compare.read_trips(args.trips)
        results = []
        for folder in (baseline, experiment):
            start = time.monotonic()
            with runtime.serve(folder, threads=loader.cores()) as call:
                print(folder.name, "seconds to service readiness", time.monotonic() - start)
                results.append(compare.trace_trips(call, trips, folder / "way_map.parquet"))
        if results[0] != results[1]:
            raise ValueError("trip results differ")
        print("matching trips", len(results[0]), "routed", sum(map(bool, results[0].values())))


if __name__ == "__main__":
    main()
