# Large areas: time, memory and disk

The commands are the same as in the [README](../README.md#try-it). What it took on a 20-core, 62 GB machine shared with other work:

| | Luxembourg | Massachusetts | Germany | Lower 48 states |
|---|---|---|---|---|
| Road segments | 0.26 million | 1.87 million | 17.6 million | 61.9 million |
| Cores used | 4 | 20 | 4 | 4 |
| Download | 0.1 GB, 20 s | 0.5 GB | 4.6 GB, 1 min | 17.5 GB, 5 min |
| `build`: time and memory | 11 s, 1 GB | 16 s, 9 GB | 25 min, 13 GB | 48 min, 15 GB |
| `build` folder | 0.1 GB | 2 GB | 8 GB | 33 GB |
| Tiles: time and memory | 10 s¹, 0.4 GB | 46 s, 4 GB | 21 min, up to 18 GB² | 1 h 45 min, up to 18 GB² |
| Finished tiles | 0.1 GB | 0.65 GB | 5.9 GB | 21 GB |

¹ With time zones, but without compiling the writer and downloading Valhalla's image, which happen once.<br>
² The limit we set. We didn't measure how much of it was needed.

"Lower 48" is a box that takes in southern Canada and northern Mexico, and Germany includes 30 km around it. While
tiles are being built, Valhalla's working files take a few times the space of the finished tiles. On
8 cores the lower 48 took 25 minutes and 1 h 13 min.

To use less memory, run `THREADS=4 docker compose up -d`, and put `setup = ["SET memory_limit = '8GB'"]` at the top of the
config for `build`. [Findings](findings.md#scale) has more.

## When to use separate workers

Start with a single parallel build. If individual parts are expensive to repeat, use
[local retries](runbook.md#retry-individual-parts). [Separate workers](objects.md) can
help when the time saved on conversion exceeds the cost of starting jobs and moving data.

The [Massachusetts benchmark](https://github.com/brad-richardson/overture-valhalla/actions/runs/52040441475)
used the 2026-12-16.0 release on GitHub-hosted runners. One checkpoint yielded 19 parts
and 2,041,558 ways. The two runs agreed on the schemas and rows of all 100 output files,
including duplicates, and on the coverage counts. Both used the same 27.46 seconds of
input preparation. The table starts from that checkpoint and excludes validation and
native tile construction.

| Conversion from the same checkpoint | Elapsed |
|---|---:|
| One four-CPU runner | 56.98 s |
| Slowest of three parallel conversion jobs | 26.26 s |
| Assembly on a separate runner | 2.45 s |
| Three jobs through assembly, including job startup, queueing and transfers | 103.74 s |

With these timings, the three jobs would need to spend less than 28.27 seconds on overhead
to finish first. Observed overhead was 75.03 seconds. The input bundles totaled 381.74 MB
and the results 369.15 MB. This measures GitHub Actions artifacts. Network cost and job
startup can differ substantially on an existing cluster.

For comparison, an earlier [London run](https://github.com/brad-richardson/overture-valhalla/actions/runs/52039195419)
took 23.15 seconds on one runner and 49.11 seconds across jobs. The writer and worker
parallelism have changed since that run. Neither sample establishes a general size threshold.
Use [Benchmark conversion](https://github.com/brad-richardson/overture-valhalla/actions/workflows/benchmark-parts.yml)
to repeat either area on the latest release.

## Preparation and assembly

This local comparison used the same cached Massachusetts extract from 2026-11-18.0 for
both builds, with four CPUs, Python 3.14.6, DuckDB 2.0.1 and a 6 GB DuckDB memory limit
during preparation. Scratch and output were on a memory-backed filesystem. Each row
measures a fresh process. Assembly starts with all 19 parts already converted.

| Stage | Elapsed | Peak process RSS | Logical reads | Logical writes |
|---|---:|---:|---:|---:|
| Prepare at [f35720b](https://github.com/brad-richardson/overture-valhalla/commit/f35720baa83af8c93bbe0c60aff2922fd3f7b6fa) | 22.26 s | 2.08 GiB | 2,576 MB | 1,050 MB |
| Prepare directly into parts | 13.27 s | 1.67 GiB | 1,673 MB | 663 MB |
| Assemble at f35720b | 2.11 s | 1.04 GiB | 1,186 MB | 409 MB |
| Assemble in way ID order | 2.40 s | 0.26 GiB | 468 MB | 409 MB |

Preparation now deduplicates only vertices matching infrastructure points. It writes
the worker inputs in one partitioned pass, avoiding a second copy of the entire dataset.
Assembly verifies worker files while copying them, sums per-source segment counts and
streams the way map in part order. A single writer traded about 0.3 seconds for lower
memory in this run. Cross-part turn and sign resolution still holds shared data in memory.

To repeat the comparison, run [prepare and resume](runbook.md#retry-individual-parts)
with an empty parts directory, then resume again into a fresh output with the completed
parts. Time each command independently. Preparation plus the first resume took 61.08 s
before and 53.25 s after. That first resume includes conversion and assembly. All 100
output tables matched by schema and row content including duplicates. Coverage matched
across 2,036,043 ways, 12,924 turn restrictions and 10,499 signs.

These are individual runs. Linux process counters (`rchar` and `wchar` in
`/proc/self/io`) include cached reads and writes. Physical storage traffic, filesystem
memory, worker peaks and native tile construction are outside the table.
