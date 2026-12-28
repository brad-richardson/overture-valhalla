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

### Regional check before retiring Python conversion

The [Massachusetts routing comparison](https://github.com/brad-richardson/overture-valhalla/actions/runs/52188448501)
used Overture 2026-12-16.0 and Valhalla 3.9.3. Python and Rust matched on all
100 output files by schema and rows, including duplicates, and on coverage
for 2,041,558 ways. All 400 trips routed with the same geometry, times,
distances and source segment sequences. The writer rejected the same time
expression on the same road. Time zones were off.

| From one 19-part checkpoint through assembly | Elapsed |
|---|---:|
| Python, one four-CPU host | 89.48 s |
| Rust, same host | 17.01 s |
| Rust, three conversion jobs and a separate assembly job | 60.93 s |

Preparation took another 25.19 s. The slowest conversion job took 5.35 s
and assembly took 2.78 s. Scheduling, runner setup and transfers outweighed
the saved conversion time. Input bundles totaled 389.60 MB and returned
results totaled 349.62 MB. Each job retried one completed part in 26–32 ms
using its local cache.

The two native builds and service startups took 54–72 s on separate hosts,
including any stock image pulls. Peak writer container memory was 5.35–5.47 GB,
including page cache. The sampled tile directory reached 2.84 GB for a
678 MB graph. These are single observations on fresh runners. The
[benchmark](../checks/benchmark_parts.py) now runs the packaged Rust converter
on both sides and pulls the service image before timing native construction.

### Earlier conversion-only measurements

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
memory in this run. The follow-up below measures changes to turn and sign resolution.

To repeat the comparison, run [prepare and resume](runbook.md#retry-individual-parts)
with an empty parts directory, then resume again into a fresh output with the completed
parts. Time each command independently. Preparation plus the first resume took 61.08 s
before and 53.25 s after. That first resume includes conversion and assembly. All 100
output tables matched by schema and row content including duplicates. Coverage matched
across 2,036,043 ways, 12,924 turn restrictions and 10,499 signs.

These are individual runs. Linux process counters (`rchar` and `wchar` in
`/proc/self/io`) include cached reads and writes. Physical storage traffic, filesystem
memory, worker peaks and native tile construction are outside the table.

## Resolving turns and signs

Each worker writes the pieces of referenced roads, junction branches and original
rules to compressed Parquet. The coordinator uses DuckDB to match rules to pieces
from any part. It processes one turn, junction or sign at a time in Python. Labels
that arrive from different parts keep their original order, including when a worker
finishes late. The largest individual rule or junction can still affect memory use.

On the same 19-part Massachusetts input as above, peak process memory for assembly
from completed parts fell from 265 MiB at `4cfddec` to 206 MiB. Elapsed time was
2.37 s before and 2.42 s after. All 100 output tables matched by schema and row
content. The new [point diagnostics](input.md#tied-infrastructure-points) classified
all 16 tied locations as identical by tags and name.

A separate synthetic check used 25,000 turns and 25,000 signs per part, with a pair
of one-way roads for each turn. With a 256 MB DuckDB budget, peak process memory
was 346 MiB for 12 parts and 361 MiB for 48 parts. This exercises the resolver in
isolation. Dense junctions, long restrictions and real-world label distributions
can cost more. Leave room for scratch files as described in the [runbook](runbook.md#plan-memory-and-disk).

### Inputs to the resolver

In a [Rust worker trial](#comparing-python-and-rust-workers) we staged just
`pieces`, `branches` and `rules` for the resolver, plus the checkpoint's connector
lookup. On Massachusetts those three tables accounted for 5.4 MiB of 441.5 MiB
of worker Parquet output. All 12,924 restrictions and 10,499 signs matched full
assembly by schema and rows, including duplicates. London also matched on all
4,254 restrictions and 236 signs.

This isolates resolution on local files. The [object store adapter](objects.md#use-a-separate-writer-host)
can now split these downloads between the resolver and the writer host. Map creation,
diagnostics and the native writer need other inputs. See the [storage trial](storage-trial.md)
for transfers across both stages.

## Streaming native input

The [hosted benchmark](../checks/benchmark_parts.py) separates container overhead,
the writer, stock Valhalla stages and service startup. Timings use successive log
timestamps from one uninterrupted build. They include each operation once, even
when DuckDB and the C++ writer run concurrently. The benchmark fails if a required
boundary disappears or moves out of order.

The builder reads way nodes as sorted Arrow batches from DuckDB. It uses nanoarrow
inside the image to pass the six numeric column buffers to C++ without formatting
or parsing coordinate strings. Both manifest formats use the same explicit ordering
by way ID and shape index. The batch framing is private to the image. Parquet remains
the input contract and the installed client needs no additional runtime dependency.

### Native construction on Texas

Use fast local scratch and leave room for the builder's working files. On the
[Texas extract](findings.md#scale) from 2026-11-18.0, moving from four to eight
threads saved about 15 seconds and used 3.3 GB more peak memory. Most of the time
saved came from building and enhancing local tiles. Moving from eight to 20
threads saved another seven seconds and used 7.3 GB more peak memory. The
hierarchy took about 34 seconds in all three builds.

One frozen transform contained 7,789,547 ways and 55,340,942 way nodes. Valhalla
3.9.3 built 2,268 local tiles, then the higher levels. All 112 trips matched
on time, distance, geometry and source segment sequence. All builds rejected
the same 22 time rules. Trips covered both directions between eight cities
by car and truck.

| Stage (seconds unless marked) | 4 threads | 8 threads | 20 threads |
|---|---:|---:|---:|
| Verification and native writer | 29.07 | 29.18 | 29.49 |
| Configuration, diagnostics, admin database and finalization | 1.49 | 2.62 | 1.71 |
| **Stock Valhalla** | 114.88 | 98.82 | 92.36 |
| ↳ Edges and sorting | 7.65 | 7.69 | 7.69 |
| ↳ Local tiles and classification | 18.29 | 11.54 | 8.49 |
| ↳ Enhancement | 19.97 | 10.80 | 6.18 |
| ↳ Hierarchy and intervening stages | 34.30 | 34.49 | 33.92 |
| ↳ Shortcuts | 5.70 | 5.68 | 5.73 |
| ↳ Restrictions and elevation | 14.05 | 14.47 | 15.88 |
| ↳ Validation and binning | 14.33 | 13.46 | 13.73 |
| ↳ Cleanup and exit | 0.58 | 0.67 | 0.74 |
| **Total inside builder** | 145.44 | 130.62 | 123.57 |
| Peak builder memory (GB) | 14.88 | 18.18 | 25.47 |
| Sampled scratch peak (GB) | 9.90 | 9.90 | 9.90 |
| Finished graph (GB) | 2.37 | 2.37 | 2.37 |

Indented rows divide the stock total. One run per thread count on a shared 20-core
Linux desktop with memory-backed scratch. The first eight cores were performance
cores. The 20-thread run used the other 12 cores as well. Builder memory includes
charged file cache, so scratch and memory figures can overlap. Time zones and the
optional sign pass were off. Image builds, container startup, service startup and
routing checks are outside these intervals.

To see the same stage markers for an existing transform, use a separate Compose
project for the trial. The builder replaces the graph in that project's volume.

```bash
docker compose build tiles
LOAD=./build THREADS=4 TIMEZONES=0 SIGNS=0 docker compose -p ov-profile run \
  --rm -T --no-deps -e OV_TIMINGS=1 tiles
```

### Which tables benefit from typed transfer?

These separate trials pinned the writer to the same four efficiency cores. The
clock covers verification, DuckDB, the pipe and writing the native files. The
second pass reversed the order. All six runs produced identical SHA-256 digests
for the 21 staged graph files and the rejection file.

| Texas writer | First pass | Return pass |
|---|---:|---:|
| Text for every table | 54.03 s | 53.90 s |
| Typed way nodes | 33.18 s | 32.33 s |
| Experimental typed transfer for every table | 25.80 s | 25.44 s |

Typed way nodes alone reduced writer time by 39% on average. The fixed-width
columns capture about three quarters of the time saved by the full prototype.
The full prototype also needed string offsets and per-column type handling.
It ran on known good inputs and lacked checks for malformed strings and integer
overflow. The writer keeps the other six tables on the existing text pipe.
No temporary text files are needed.

### Earlier text adapter measurements

The earlier adapter verified the transform, sorted each part by its explicit keys
and piped text rows in table and part order. This removed the temporary text
copy of the entire input. Large sorts can still spill to the tile volume.

Using the same Massachusetts transform and DuckDB 2.0.1, the following local
measurements isolate the Python adapter. They include manifest verification and
exclude the native writer and graph construction. The streaming run used a pipe
to a byte counter. Temporary files were sampled every 20 ms.

| Adapter | Peak process RSS | Temporary files observed | Elapsed |
|---|---:|---:|---:|
| Materialize text files | 144 MiB | 1,145 MB | 7.92 s |
| Stream with a 128 MB DuckDB budget | 132 MiB | 0 MB | 8.62 s |

These are individual runs. In a separate test with ten million shape rows in
reverse order in a single part, the adapter needed about 236 MB of spill space.
The native writer and adapter run concurrently, and the writer still needs space
for its own working files alongside any existing graph.

### Where the time goes in a London build

These local measurements used the same 2026-12-16.0 extract as the
[tile replay](routing-evidence.md#native-tile-replay), four CPUs on a shared host,
memory-backed scratch space, Python 3.14, DuckDB 2.0.1 and Valhalla 3.9.3.
There were 247,246 input segments and 322,926 output ways.

| Stage | Seconds |
|---|---:|
| Prepare three parts from cached sources | 7.5 |
| Make ways and nodes in parallel | 7.4 |
| Resolve turns and signs, write the map and report | 0.2 |
| Verify and stream the transform through the C++ writer | 1.75 |
| Valhalla from edge construction through cleanup | 6.55 |

The first three rows use the converter's stage timers. The last two use start
and finish times inside the writer container. They exclude image startup,
admin database creation and routing. Time zones and the optional sign pass
were off. These are individual observations, with different stages measured
in separate runs.

## Comparing Python and Rust workers

We tried a [standalone Rust worker](https://github.com/brad-richardson/overture-valhalla/tree/5edcd24fccd118a22acfedbc829ba3b5efb7d286/experiments/worker)
on the same prepared Parquet inputs as the Python worker. It converts one part at a time
without loading Valhalla. Preparation, global turn and sign resolution, the C++ writer and
Valhalla stayed the same. The normal install still uses Python.

| Area | Parts | Serial worker time, Python → Rust | Largest worker RSS, Python → Rust | Four CPUs from checkpoint to transform, Python → Rust |
|---|---:|---:|---:|---:|
| London | 3 | 17.55 → 2.46 s | 323 → 140 MiB | 7.59 → 1.37 s |
| Massachusetts | 19 | 123.74 → 17.25 s | 336 → 144 MiB | 36.46 → 7.09 s |

Serial time sums one fresh process per part on one CPU, including startup, verification
and writing results. RSS measures a single worker. Overall peak build memory can be higher.
The four-CPU measurement starts again with no converted parts. It compares ordinary
local resume with parallel Rust processes followed by verified cache assembly in Python.

**What that saves on a build.** With cached sources, preparation took 5.15 s in London
and 13.97 s in Massachusetts. Native construction took 10.73–12.72 s and 51.97–52.58 s,
respectively. Holding native time at the mean of each pair, the stage sums estimate
**24.5 → 18.2 s** and **102.7 → 73.3 s**. This credits only the transform savings
to Rust. The roughly sevenfold worker speedup translates to about 25–29% less time
from cached sources to tiles. These are separate, single observations on a shared
Linux host with memory-backed scratch space. They exclude downloads, compilation,
container startup, time zones, the optional native sign pass and routing.

We used London 2026-12-16.0 and Massachusetts 2026-11-18.0, CPython 3.14.6,
DuckDB 2.0.1, Rust 1.101.0 in release mode and Valhalla 3.9.3. All ten tables
per part matched by schema and typed rows including duplicates (23,843,020 rows).
After assembly, coverage and all 23,792,854 rows also matched. We excluded fresh
build IDs and compared values independently of file encoding and row order.
All [800 trips](../checks/trips) routed with identical shapes, times, distances and
traced way IDs. The comparison covers route behavior. Tile bytes can differ.

The experiment clears the threefold conversion target. A first pass differed on
117 way map rows because a floating-point square rounded differently. Matching Python's
calculation resolved those differences on this host. The first prototype also
sorted some non-ASCII route references differently. The packaged trial below
uses the same Unicode version as Python 3.14.

### Packaged worker trial

The [experimental Linux wheel](https://github.com/brad-richardson/overture-valhalla/tree/23fa6821bd62b0a58701d75c64fc1b44da4d3955/experiments/worker)
made conversion faster on every extract. These measurements describe that trial.
For current installation instructions, see [the packaged converter](worker-wheels.md).

The CLI and Python entry point ran the same binary. Each invocation read one
format 3 part, wrote nine Zstd Parquet files and sealed a receipt. The
[current worker](worker.md) adds an inference report.
[Hosted trials](https://github.com/brad-richardson/overture-valhalla/actions/runs/52154933157)
built and installed native wheels on Ubuntu 24.04 x86-64 and ARM64. Tests ran with
Rust removed from the search path. They covered repeated coordinates, close speed
boundaries, connector placement, Unicode labels, rejected inputs, and a truck ban
and signed exit crossing part boundaries. One custom stop input exposed a difference
between a null tag and an absent key. The corrected worker and the
[reference tests](../tests/test_build.py) cover that distinction.

We measured the installed wheel on a shared x86-64 Linux host with four CPUs,
memory-backed scratch space, Python 3.14.6, DuckDB 2.0.1 and Rust 1.101.0.
These are single observations. Each pair shows Python followed by Rust.
Serial time and peak RSS use one fresh process per part on one CPU. Transform
time includes parallel conversion and verified assembly from the prepared plan.
It excludes preparation, tile construction and routing.

| Area and release | Parts | Serial seconds | Peak MiB per worker | Transform seconds | Assembled Parquet MB |
|---|---:|---:|---:|---:|---:|
| Boston 2026-10-21.0 | 2 | 12.84 → 1.83 | 324 → 141 | 8.99 → 1.70 | 29.47 → 28.06 |
| London 2026-11-18.0 | 3 | 21.67 → 2.96 | 337 → 138 | 9.39 → 1.74 | 43.92 → 42.90 |
| Nairobi 2026-12-16.0 | 1 | 5.57 → 0.70 | 265 → 114 | 5.25 → 0.83 | 12.98 → 12.43 |
| London 2026-12-16.0 | 3 | 21.79 → 3.04 | 335 → 141 | 9.30 → 1.75 | 43.76 → 42.81 |

Boston used segments and infrastructure points. The other extracts also used
divisions and their areas. All 5,679,575 worker rows and 6,560,320 assembled rows
matched by schema and value, including duplicates. Coverage and source counts
matched too. Worker files totaled 112.81 MB with Python and 108.98 MB with Rust.
Disabling dictionary encoding for high-cardinality fields and delta-encoding way
IDs reversed the first wheel's size increase.

On December's London extract, we built fresh Valhalla 3.9.3 tiles from the Python
output and from the packaged worker output with the sorted map disabled. All
[400 trips](../checks/trips/london.csv) routed with identical shapes, times,
distances and traced way IDs. The native parser reported the same 13
[time rule rejections](routing-evidence.md#find-the-original-segment-for-a-rejected-time)
with matching source attribution. Reading the way parts directly also reproduced
every [attribution result](routing-evidence.md#route-segment-attribution) from the
earlier sorted-map run, including the first differing edges.

The [integrated worker](worker.md) addresses three issues from that trial.

- The Python coordinator handles verification, staging,
  simultaneous attempts and reuse of completed parts.
- The Linux workflow builds against glibc 2.17 and checks the resulting wheel
  for compatibility. The original local binary depended on glibc 2.34.
- Route numbers follow the running Python interpreter. For example, Python 3.11
  leaves a US reference beginning with U+11F50 (Kawi digit zero) unprefixed.
  Python 3.14 adds `US`. The worker tests cover both versions.

## Source columns on ways

In a separate variant of the [worker study](#comparing-python-and-rust-workers) we
appended `segment_id`, `source`, `from_frac` and `to_frac` to each way and omitted
the per-part map. Selecting those columns with `way_id` reproduced all 2,358,969
mapping rows across both regions. Selecting the original way columns reproduced
the way rows too. We checked counts and typed multiset differences in DuckDB.

| Massachusetts, 19 parts | Separate map | Source columns on ways |
|---|---:|---:|
| Worker output for ways and mapping only | 62.34 MiB | 56.94 MiB |
| Local lookup for the first trip | 8.7 ms | 9.3 ms |
| Local lookup for all 400 trips | 81.5 ms | 104.5 ms |

The sizes are before assembly. The separate lookup used a compacted 42.4 MiB
map sorted by way ID. The other lookup selected the files containing the requested
ID ranges, two for the first trip and all 19 for the batch. Times are medians of
seven warm queries with two DuckDB threads. They exclude routing, build ID checks
and network access. The test covers worker output and local queries only.

Format 3 now stores source information on ways. Local lookups also check the selected
files against the build manifest, which adds reads beyond those measured here.
The [sorted export](input.md#keeping-tiles-and-segment-ids-together) remains enabled
by default for repeated or remote lookups.

## Remote way map lookups

Sorting by way ID helps most on individual routes. For a comparison covering much
of a region, batch the trips. Each build needs just one lookup of the distinct way
IDs, and the comparison reads only the way and segment ID columns.

| Area and lookup | Layout | Groups fetched | HTTP requests | MB | ms |
|---|---|---:|---:|---:|---:|
| London, one trip | Sorted | 8 / 20 | 10 | 2.73 | 100 |
| London, one trip | Shuffled | 20 / 20 | 22 | 8.95 | 129 |
| London, 400 trips | Sorted | 20 / 20 | 22 | 5.50 | 147 |
| London, 400 trips | Shuffled | 20 / 20 | 22 | 7.70 | 136 |
| Massachusetts, one trip | Sorted | 12 / 125 | 15 | 4.32 | 116 |
| Massachusetts, one trip | Shuffled | 125 / 125 | 128 | 53.86 | 181 |
| Massachusetts, 400 trips | Sorted | 125 / 125 | 132 | 39.83 | 201 |
| Massachusetts, 400 trips | Shuffled | 125 / 125 | 128 | 49.67 | 149 |

Both batches fetched every group. Sorting still reduced the bytes transferred
because the columns compressed better. It gave no consistent speedup for bulk
lookups. The reader uses an exact list of IDs for short or sparse queries. At
4,096 distinct IDs or more it checks the group ranges in the footer and uses a
semi join if no group can be skipped. This keeps the faster join from pulling
in groups between distant IDs on sparse routes.

We used [fixed trips](../checks/trips) traced with Valhalla 3.9.3 in London
(2026-12-16.0, 322,926 ways, 23,592 distinct ways requested) and Massachusetts
(2026-11-18.0, 2,036,043 ways, 47,205 requested). Both layouts used Zstd and
16,384 rows per group. The control orders the same rows by a hash of the way ID.
The benchmark checks the returned rows against the local map.

Each column shows the median of 400 individual lookups or five runs of one batch.
A group counts when a response includes the start of its first segment ID data
page, including any prefetch. Requests include HEAD and GET. MB counts response
bodies in decimal megabytes. Times include a fresh DuckDB 2.0.1 connection,
metadata and row reads on four CPUs over loopback HTTP. They exclude routing,
tracing and comparison logic. Network latency and object store costs will vary.

To repeat on a [matching build](input.md#reading-a-remote-way-map), start Valhalla
for the chosen region and run the following from the repository root. The script
serves each file on loopback and deletes the temporary shuffled copy on exit.

```bash
uv run python checks/benchmark_lookup.py build/way_map.parquet checks/trips/london.csv \
  --url http://127.0.0.1:8190
```
