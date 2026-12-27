# What passes through the object store?

For the [London extract](../checks/regions.toml) on Overture 2026-12-16.0, the
resolver read **1.16 MB** of the **38.06 MB** that direct assembly downloaded.
Splitting assembly moved most reads to the writer host. Together the two stages
read an extra 59,057 bytes and wrote 53,194 bytes. Use direct assembly if the
same machine does both jobs.

## A three-part run

We ran the [object store API](objects.md) against a fresh RustFS server on
loopback. Both assembly paths used the same receipts. We reversed their order
for resolution. Coverage, schemas and sorted rows matched across all 20 Parquet
files, including the sorted way map.

| Stage | GETs | Bytes read | New PUTs | Bytes written | Rejected PUTs (412) | Seconds |
|---|---:|---:|---:|---:|---:|---:|
| Publish checkpoint | 0 | 0 | 7 | 43,535,681 | 0 | 0.28 |
| Repeat publication | 7 | 43,535,681 | 0 | 0 | 7 | 0.15 |
| Convert all parts sequentially | 10 | 43,174,574 | 26 | 37,691,431 | 4 | 26.58 |
| Retry part 0 | 12 | 32,423,222 | 0 | 0 | 10 | 9.45 |
| Direct assembly | 34 | 38,060,363 | 0 | 0 | 0 | 0.52 |
| Resolve | 14 | 1,162,134 | 4 | 53,194 | 0 | 0.22 |
| Materialize on writer host | 28 | 36,957,286 | 0 | 0 | 0 | 0.44 |

**Save successful receipts.** Retrying part 0 returned the same receipt and
stored no new objects, but still ran conversion. Two GETs downloaded the plan
and input. Ten more read 15,208,514 bytes to verify the existing objects after
conditional PUTs failed. Repeating publication also read back the full checkpoint.

Bytes count successful object payloads. The script reports the size of rejected
objects separately because a server can reject a PUT before receiving the full
body. This trial excludes HTTP overhead, preparation, equivalence checks and
tile construction. The timings include local computation on four logical CPUs.
Cloud latency, billing, contention and provider compatibility remain unmeasured.

Scratch was empty after each stage. Cleanup took 0.05 seconds to check the
inventory, delete the 37 objects created (81,280,306 bytes), confirm the bucket
was empty and remove it. Only the benchmark lists and deletes objects.
For shared storage, retain the objects referenced by any active job.

## Repeat the check

Use a local [RustFS 1.1.0 executable](https://github.com/rustfs/rustfs/releases/tag/1.1.0)
and any fresh checkpoint. The example below fetches the London inputs if needed.
Substitute an available Overture release if the original has retired. The run
above used Python 3.11.15, DuckDB 2.0.1 and boto3 1.45.8.

```bash
PYTHONPATH=checks uv run python - <<'PY'
from pathlib import Path
from release import fetch, write_config
from overture_valhalla.loader import build

config = write_config(fetch("2026-12-16.0", "london"), "london")
build(config, Path("build/storage-plan"), prepare_only=True)
PY
uv run --with 'boto3==1.45.8' python checks/benchmark_objects.py build/storage-plan \
  --rustfs /path/to/rustfs
```

The [script](../checks/benchmark_objects.py) starts its own server with
temporary credentials, storage and a random bucket. It accepts no external
endpoint or bucket. Allow local space for the store, worker scratch, two
assembled outputs and sorting. The checkpoint stays in place for another run.
