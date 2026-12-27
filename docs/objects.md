# Move conversion work through object storage

Most builds can use [local files](runbook.md#retry-individual-parts). If workers cannot
share a filesystem, each can fetch its own part from an existing S3-compatible store.
The coordinator can resolve turns and signs without fetching road geometry.
Tile construction still runs on one machine.

## Use the same stages locally and on workers

Use [`Local` or `Store`](../src/overture_valhalla/pipeline.py) when a scheduler decides
which attempts to retry. For an ordinary laptop build, the [CLI](runbook.md#retry-individual-parts)
can still run parts in parallel and fill gaps on resume.

| Operation | Return value | Where it runs |
|---|---|---|
| `prepare(config)` | `(plan_id, count)` | Coordinator with access to the sources |
| `convert(plan_id, index)` | `(index, result_digest)` | Any worker with access to that part |
| `assemble(plan_id, receipts, out)` | Build summary | Coordinator with a fresh output path |

The plan ID and result digests are strings. Save the plan ID, count and each receipt
as it arrives. Send only the plan ID and zero-based index to each task. On restart,
reuse the same plan and resubmit missing tasks. If two attempts succeed, choose
one receipt for that index. Assembly requires exactly one per index in any order.
It checks all receipt metadata before copying worker tables, verifies each file as
it arrives and publishes the transform only after resolution succeeds. It never
starts a conversion. Use `export_map=False` to [omit the sorted map](input.md#keeping-tiles-and-segment-ids-together).

Both `Local.convert` and `Store.convert` accept `worker="rust"` after
[installing the wheel](worker-wheels.md) on the converting hosts. Python is
the default. Only conversion needs the wheel. A coordinator can select and
assemble compatible receipts from both workers.

### Shared filesystem

Start with the [quickstart](../README.md#try-it) config and a new pair of directories
for this job. Both directories must be accessible to the machines doing the work.

```bash
uv run python - <<'PY'
from pathlib import Path
from overture_valhalla.pipeline import Local

job = Local(Path("build/plan"), Path("build/parts"))
plan_id, count = job.prepare(Path("data/lu.toml"))
receipts = [job.convert(plan_id, i) for i in range(count)]
job.assemble(plan_id, receipts, Path("build/candidate"))
PY
```

The loop runs sequentially. Replace it with your scheduler to distribute work.
A local retry verifies and reuses a completed part. The plan and parts directories
can also come from `prepare` and `convert-part` in the CLI. Each `complete` file
contains the digest for its directory. Keep the input and all published results
immutable.

### Object storage

Use the same checkout, Python and package versions on each machine. Start with the
[quickstart](../README.md#try-it) config. Choose an existing bucket
and a private prefix with appropriate access for the source data. Set the bucket name
in `OV_BUCKET` and configure your normal SDK credentials on each machine.

```bash
uv run --with boto3 python - <<'PY'
import os
from pathlib import Path

import boto3
from overture_valhalla.pipeline import Store


def store():
    return Store(boto3.client("s3"), os.environ["OV_BUCKET"], "routing/example")


def worker(task):
    plan_id, index = task
    return store().convert(plan_id, index)


coordinator = store()
plan_id, count = coordinator.prepare(Path("data/lu.toml"))
print(plan_id, count, flush=True)
tasks = [(plan_id, i) for i in range(count)]
receipts = list(map(worker, tasks))
coordinator.assemble(plan_id, receipts, Path("build/remote-candidate"))
PY
```

`Store.prepare` uploads a temporary local checkpoint and removes the temporary
directory. If you already have a checkpoint, use `coordinator.publish(Path("build/plan"))`
instead. Create the client on each worker. A remote retry can repeat conversion.
Conditional writes verify an existing object when attempts publish the same bytes.

Pass `scratch=Path(...)` for temporary files on an existing local filesystem.
Local conversion always stages beside the numbered result for atomic rename.
Remote workers need space for one input and its converted tables. The coordinator
uses scratch for metadata, global inputs and DuckDB work. Worker Parquet downloads
go directly into private staging on the output filesystem. This saves a second
local copy. Use `assemble` when the same host will resolve turns and build tiles.

## Use a separate writer host

When the driver has limited disk or the writer is closer to the bucket, replace
`coordinator.assemble(...)` above with

```python
resolution_id = coordinator.resolve(plan_id, receipts)
print(resolution_id)
```

The resolver fetches the connector lookup and only `pieces`, `branches` and `rules`
from each part. Save the returned ID. It pins the plan, the chosen attempts and
the resulting signs, restrictions and diagnostics. On the writer host, set
`OV_RESOLUTION` to that ID and use the same bucket and prefix.

```bash
uv run --with boto3 python - <<'PY'
import os
from pathlib import Path

import boto3
from overture_valhalla.pipeline import Store

writer = Store(boto3.client("s3"), os.environ["OV_BUCKET"], "routing/example")
writer.materialize(os.environ["OV_RESOLUTION"], Path("build/candidate"), export_map=False)
PY
LOAD=./build/candidate docker compose up --build
```

The host downloads and verifies the remaining tables directly from the store.
The native writer reads a normal local transform and needs no bucket credentials.
Keep room for the transform and tiles on that host. If materialization fails,
retry with the same ID and a fresh output path. Retain all referenced objects
until the job finishes.

In the [London storage trial](storage-trial.md), the resolver read 1.16 MB
and the writer host read 36.96 MB. One-host assembly read 38.06 MB. Splitting
moves the downloads to the host that uses them and adds a small exchange of
metadata and resolved tables.

## Use an existing Spark cluster

The [example](../examples/spark_parts.py) sends each Spark task a plan ID and one part
index. Only the result references come back to the driver. The driver stops Spark
before resolving cross-part turns, signs and restrictions. Use the ordinary tile
writer on the resulting directory. Native graph construction stays on one machine.

Install this checkout and boto3 on the driver and workers, with the same converter
and Python environment used for preparation. Each machine needs its own access to the
bucket. With Spark configured on the driver, run

```bash
spark-submit examples/spark_parts.py build/plan --bucket "$OV_BUCKET" \
  --prefix routing/example --out build/spark-candidate
```

To use Rust for the Spark tasks, install the wheel in each executor's Python
environment and add `--worker rust` to the example command.

To prepare directly from the driver's config, replace `build/plan` with
`--config data/lu.toml`. Add `--no-way-map` to skip the sorted export.
For a [separate writer host](#use-a-separate-writer-host), replace `--out build/spark-candidate`
with `--resolve-only`. The driver prints the resolution ID. Choose whether to
export the map when you call `materialize` on the writer host.

For a local trial, the following command starts two Spark tasks at a time and uses
the same bucket. Use the same Python version for `prepare`. This example was checked
with Python 3.11, Java 17 and PySpark 3.5.10 using an S3 emulator. It requires a
Java installation. The regular CLI needs none of the Spark dependencies.

```bash
uv run --with boto3 --with 'pyspark==3.5.10' spark-submit --master 'local[2]' \
  examples/spark_parts.py build/plan --bucket "$OV_BUCKET" \
  --prefix routing/example --out build/spark-local
```

On London 2026-12-16.0, three conversion tasks on two local Spark slots produced
the same coverage, schemas and rows as shared-file assembly across all 19 Parquet
files with the sorted export off. The same check passed with Python and Rust
executors using `--resolve-only` followed by `materialize` on the host.
This exercise used an S3 emulator. It excludes
network performance and provider-specific behavior.

The example collects all references in memory. Spark can retry individual tasks within
a job. Restarting the example submits every part again. Use the Python API above to
save references in an existing scheduler and resume across jobs.

## Storage contract

- The client must support `get_object` and single-request `put_object` with SHA-256
  checksums and `IfNoneMatch="*"`. Keep each file within the store's single-upload
  limit. The Python package has no required cloud SDK.
- Each key is `<prefix>/sha256/<digest>`. A worker reads the plan and its own segment
  file. It publishes its result metadata after all referenced files have been uploaded.
  Retrying a write verifies the existing object's bytes. The store adapter never lists,
  renames, overwrites or deletes objects.
- Keep inputs immutable and accept plans and receipts only from trusted jobs. A digest
  checks contents but cannot establish who produced them. Use a separate prefix for each
  access boundary. Keep all referenced objects until every dependent job has finished.
  Failed jobs can leave unreferenced objects, so plan retention for that prefix.
