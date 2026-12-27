# Move conversion work through object storage

Most builds can use [local files](runbook.md#retry-individual-parts). If workers cannot
share a filesystem, each can fetch its own part from an existing S3-compatible store.
Only the coordinator needs the global tables. Conversion still runs locally on each
worker and tile construction still runs on one machine.

## Run a small job

Use the same checkout, Python and package versions on each machine. Prepare a local
checkpoint following the [quickstart](../README.md#try-it). Choose an existing bucket
and a private prefix with appropriate access for the source data. Set the bucket name
in `OV_BUCKET` and configure your normal SDK credentials on each machine.

```bash
uv run overture-valhalla prepare data/lu.toml --out build/plan
uv run --with boto3 python - <<'PY'
import os
from pathlib import Path

import boto3
from overture_valhalla.objects import Store


def store():
    return Store(boto3.client("s3"), os.environ["OV_BUCKET"], "routing/example")


def worker(task):
    plan_id, index = task
    return store().convert(plan_id, index)


coordinator = store()
plan_id, count = coordinator.publish(Path("build/plan"))
print(plan_id, count, flush=True)
tasks = [(plan_id, i) for i in range(count)]
receipts = list(map(worker, tasks))
coordinator.assemble(plan_id, receipts, Path("build/candidate"))
PY
```

This runs the workers sequentially to check the transfer path. To distribute the work,
submit each `(plan_id, index)` pair to the same worker function on your execution system.
Create the SDK client on the worker. Keep the returned `(index, result_digest)` pairs
with the plan ID and count in the coordinator's job record. Both IDs are strings.
Recording each result as it arrives lets you resubmit only missing tasks. If two attempts
succeed, select one result for that index. Assembly accepts one pair per index in any order,
verifies the files and resolves turns and signs before writing a fresh local transform.

Workers temporarily need space for their prepared input and converted tables.
The coordinator stages all converted parts in addition to writing the final transform.
Pass `scratch=Path(...)` to `convert` or `assemble` to use an existing local directory
instead of the default temporary area.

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

For a local trial, the following command starts two Spark tasks at a time and uses
the same bucket. Use the same Python version for `prepare`. This example was checked
with Python 3.11, Java 17 and PySpark 3.5.10 using an S3 emulator. It requires a
Java installation. The regular CLI needs none of the Spark dependencies.

```bash
uv run --with boto3 --with 'pyspark==3.5.10' spark-submit --master 'local[2]' \
  examples/spark_parts.py build/plan --bucket "$OV_BUCKET" \
  --prefix routing/example --out build/spark-local
```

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
