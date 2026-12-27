"""Compare single-host and independent conversion of the same public Overture checkpoint."""

import json
import shutil
import sys
import tempfile
import time
from functools import partial
from pathlib import Path

import duckdb
import release

from overture_valhalla import checkpoint, loader, manifest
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


def prepare(config, version, area):
    start = time.monotonic()
    n = loader.build(config, PLAN, prepare_only=True)["parts"]
    prepared = time.monotonic()
    control = ROOT / "control"
    loader.resume(PLAN, control)
    local = time.monotonic() - prepared
    expected = fingerprint(control)
    if n < WORKERS:
        raise ValueError(f"{area} has only {n} parts, reduce the benchmark worker count")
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
        "local": local,
        "input_bytes": sum(size(ROOT / f"input-{i}") for i in range(WORKERS)),
        "expected": expected,
        "start": time.time(),
    }
    (PLAN / "reference.json").write_text(json.dumps(reference))


def worker(i):
    source = ROOT / f"input-{i}"
    start = time.monotonic()
    n = checkpoint.read(source)["parts"]
    # Give each host the same local parallelism as the control. Workers only see their
    # assigned input files, and return independent, verified results for each index.
    parts = range(i, n, WORKERS)
    loader._run(partial(loader.convert_part, source, cache=RESULTS), parts)
    seconds = time.monotonic() - start
    (RESULTS / f"time-{i}.json").write_text(json.dumps(seconds))
    credit(RESULTS)
    (RESULTS / "licenses.md").rename(RESULTS / f"licenses-{i}.md")
    print(f"Worker {i} converted {len(parts)} parts on {loader.cores()} CPUs in {seconds:.2f} s")


def assemble():
    reference = json.loads((PLAN / "reference.json").read_text())
    durations = [json.loads((RESULTS / f"time-{i}.json").read_text()) for i in range(WORKERS)]
    out = ROOT / "assembled"
    start = time.monotonic()
    loader.resume(PLAN, out, cache=RESULTS)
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
    print(f"""## {reference["area"].title()} conversion on Overture {reference["release"]}

All {len(actual["tables"])} tables and coverage counts matched across {reference["parts"]} parts.
The control used {reference["cores"]} CPUs for {actual["coverage"]["counts"]["ways"]:,} ways.
Each run started from the same checkpoint. Fetching inputs, verifying equivalence and native tile construction are outside the comparison.

| Measurement | Seconds |
|---|---:|
| Shared preparation | {reference["prepare"]:.2f} |
| One runner from checkpoint | {reference["local"]:.2f} |
| Slowest independent worker | {max(durations):.2f} |
| Final assembly | {assembly:.2f} |
| Distributed elapsed including runner setup, transfers and queueing | {elapsed:.2f} |

Workers took {", ".join(f"{t:.2f}" for t in durations)} seconds.
Worker input bundles totaled {reference["input_bytes"] / 1e6:.2f} MB and results {size(RESULTS) / 1e6:.2f} MB before artifact transport.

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
