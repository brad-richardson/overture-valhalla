# Repeat a build and try it before switching over

Use a separate output folder, Compose project and port for each candidate. A new tile build
replaces the graph in its project's volume. Keep the previous project running while you test.

## Choose a tile writer

The [quickstart](../README.md#try-it) builds from source. For Linux x86-64 you can skip
compilation with a prebuilt image for the same commit and the default Valhalla version.

1. Find your commit with `git rev-parse HEAD`. Open the matching push to `main` in
   [Tests](https://github.com/brad-richardson/overture-valhalla/actions/workflows/tests.yml).
2. Copy the `export OV_BUILDER_IMAGE=...` and `docker pull ...` commands from the job summary.
   The image tag includes the Valhalla version and full commit. The commands use the digest
   so you can keep using the same bytes. Keep these commands with the build record.
3. In that shell run `uv run overture-valhalla demo`, or use `docker compose up -d --no-build`
   with an existing [transform](input.md). Both use the selected image. The service still
   runs the stock Valhalla image.

The [workflow](../.github/workflows/tests.yml) publishes after the Python and Valhalla tests pass
on the main repository and a routing check passes on the image itself. Access depends on
[GitHub package permissions](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry).
For a private package, sign in to `ghcr.io` with read access. If the image is unavailable, you
use a different Valhalla release, or you changed the writer, build locally instead.

```bash
unset OV_BUILDER_IMAGE
docker compose build tiles
```

## Check tile reproducibility

Run [Check tile reproducibility](https://github.com/brad-richardson/overture-valhalla/actions/workflows/benchmark-tiles.yml)
on demand for London or Massachusetts. Select a supported release of Valhalla, or leave
the version blank to use the default. The job downloads one Overture release, converts it
once and repeats the native build with 1, 4, 1 and 4 workers. The summary reports
differences against the first build. The job publishes no tiles.

To run locally on Linux with Docker, choose an area covered by the [fixed trips](../checks/trips).
The second command reuses a London transform and skips the Overture download.

```bash
uv run python checks/benchmark_tiles.py --area london
uv run python checks/benchmark_tiles.py --area london --transform build/london --workers 1 4 1
```

Keep the **same transform** across repeats. Each new conversion assigns a fresh dataset ID
to protect [segment lookup](input.md#keeping-tiles-and-segment-ids-together). The benchmark
holds that ID fixed. It uses stock routing, with the optional sign pass and time zones off.
It checks the graph file inventory, every byte of each `.gph` and each trip's reachability,
shape, traced ways, length and duration. It needs temporary space for two builds at a time.

- By default a changed Valhalla tileset ID or unused bits in complex turn restrictions
  are reported. The latter can also change the affected tile's checksum. See the
  [London result](routing-evidence.md#native-tile-replay).
- A changed trip, missing or extra tile, checksum-only change, reordered restriction
  or unexplained byte difference fails the check. A run without any routed control trips
  also fails. The report shows an example file per category.
- Use `--strict` or the workflow's strict option to require byte equality. The
  [decoder](../checks/benchmark_tiles.py) recognizes the little-endian layouts of
  3.9.0 through 3.9.3. Review the header and restriction fields before extending it.
  An unrecognized version requires byte equality.

## Prepare to build offline

On the machine and account that will do the build, start with the checkout and either writer
above. While connected, prepare the environment, DuckDB extensions and service image.

```bash
uv sync --locked
uv run python -c 'import duckdb; duckdb.execute("INSTALL spatial; INSTALL httpfs")'
docker compose pull valhalla
git rev-parse HEAD
docker compose config --images
```

Keep the lock file, commit, image IDs, config, original Parquet files and release together.
For example, `uv run python examples/fetch.py LU` writes the release to `data/lu/release.txt`.
Replace remote URLs, database queries and globs with local snapshots. Check `setup` for
extensions and network calls of your own. Keep the same Python and DuckDB versions and the
extension cache. A change to any of these can require another download.

For a small rehearsal, run the [closure demo](closure-demo.md) once while connected to get
its two input files and configurations. After disconnecting, repeat both transforms.

```bash
uv run --offline --locked overture-valhalla build build/closure-demo/before.toml --out build/blue
uv run --offline --locked overture-valhalla build build/closure-demo/after.toml --out build/green
```

Each transform gets a new [build ID](input.md#keeping-tiles-and-segment-ids-together).
Compare input hashes, settings, coverage and results across runs. Keep each transform's
`way_map.parquet` with its own tiles.

### Time zones

The rehearsal has no time rules. It uses `TIMEZONES=0`, which **ignores rules for specific
times of day**. To use time rules offline, first save the database while connected.

```bash
mkdir -p data
docker run --rm --entrypoint sh ghcr.io/valhalla/valhalla:3.9.3 \
  -c 'cd "$(mktemp -d)" && valhalla_build_timezones' > data/timezones.sqlite
sha256sum data/timezones.sqlite > data/timezones.sha256
```

Use the same release as your service. Before the first `up`, verify the file and copy it into
each new project's tile volume. Use only fresh projects. The tile writer reuses this file.

```bash
sha256sum -c data/timezones.sha256 && test -s data/timezones.sqlite &&
docker compose -p ov-green run --rm -T --no-deps --pull never --entrypoint sh tiles \
  -c 'cat > /tiles/timezones.sqlite' < data/timezones.sqlite
```

Repeat for `ov-blue` and set `TIMEZONES=1` for both projects below. The quickstart map uses
online map styles and tiles. The saved closure demo works offline.

For `compare` and the [known-answer checks](cases.md#compare-the-source-and-the-tiles),
set `OV_TIMEZONE_DB` to reuse a local Valhalla database. For example,

```bash
OV_TIMEZONE_DB="$PWD/data/timezones.sqlite" uv run python checks/expected.py --evidence --city london
```

This mounts the file read-only for builds that need time zones. Use a closed,
standalone SQLite file compatible with the selected Valhalla release. The writer
checks for zone rows and records the file's SHA-256 as `tiles.timezone_sha256`
in the graph manifest. The hash identifies the input. It cannot verify the
boundary data or the interpretation of a time expression.

With Compose, use the volume instructions above and set `CHECK_COVERAGE=1`
to enable an extra read-only pass over road tiles. In the graph manifest,
`tiles.coverage` counts node records, records with no admin or time zone index,
and records marked as driving on the right. An index of zero is expected when
that feature is disabled. Compare the assignments with the separate
[sample of country polygons](input.md#country-coverage). A nonzero index can
still point to the wrong country.

## Restart after input preparation

The ordinary `build` command keeps no checkpoint. For a large input, choose a **new** directory
outside the output folder. These examples use the Luxembourg config from the quickstart.

```bash
uv run overture-valhalla build data/lu.toml --out build/first --checkpoint build/prepared
uv run overture-valhalla resume build/prepared --out build/retry
```

The first command verifies and combines the sources, places points, optionally identifies roundabouts and
assigns connector node IDs. It saves that state, then continues through normal conversion.
After the `complete` marker appears you can copy the entire checkpoint and run the second
command with no config, original inputs or setup SQL. The snapshot includes road data and source
names. Give it the same access controls as the source data. Only open trusted snapshots.

The checkpoint uses a [private worker format](worker.md). Use the same checkout and Python and package versions.
By default, resume verifies the plan and files, converts all parts and resolves
turns and signs together. It uses a fresh build ID and requires a new output directory. Keep
the matching output folder or exported map with its tiles. Changes to source data or options need a new
build. Recreate checkpoints after upgrades. Restart native construction from the complete transform.

Use `--scratch DIR` for the main DuckDB database and its spill files. Keep it separate
from the checkpoint. A build without a checkpoint also writes temporary worker inputs
there. With `--checkpoint` or `prepare`, allow room on the checkpoint filesystem for
the worker inputs and temporary partitions. The coordinator stages the resolver inputs
on the output filesystem and uses the scratch database for larger joins and sorts.
`resume` uses one DuckDB thread and a 256 MB DuckDB memory limit for the coordinator.
It skips the original setup SQL. The memory limit excludes worker processes and some
allocations within the coordinator. Use process or container limits if needed.

### Conversion worker

The [package](worker-wheels.md) includes the Rust converter used by `build`,
`convert-part` and `resume`. Python launches an independent process for each
new part and verifies the results before publication. Check `workers` in
`manifest.json` for the worker version and executable digest. The
[upgrade notes](worker-wheels.md#upgrading-from-the-two-package-trial) cover the
earlier standalone worker.

### Retry individual parts

To stop after preparation, use `prepare`. To keep successful work across interruptions, pass
`--parts` to `resume`. Choose a separate directory per plan. These commands use ordinary
files and the same worker code as the single-machine build.

```bash
uv run overture-valhalla prepare data/lu.toml --out build/plan
uv run overture-valhalla resume build/plan --parts build/parts --out build/candidate
```

If a worker stops, run the second command again. Use a fresh output path if the candidate
already exists. Existing parts are verified first. A missing part is built from its prepared
input. A damaged or incompatible part stops assembly. Move its numbered directory aside,
restore its original input if necessary, and retry. Leave all published files immutable.

To run a worker separately, take its zero-based index from the range `0` through
`parts - 1` in `plan.json`. For example, to run the first part on another machine, copy
`plan.json`, `complete` and `segments.0000.parquet` into a directory named `build/plan`
on that machine and run

```bash
uv run overture-valhalla convert-part build/plan 0 --parts build/parts
```

Copy the completed `build/parts/0000` directory back before running `resume` with
`--parts`. Copy each part as a unit. The result includes its own checksums, the original
plan digest, counts and the Parquet rows needed to resolve turns and signs across parts.
IDs are assigned by part index within one plan. Completion order does not change them.
The coordinator needs the original plan and marker, `nodes.parquet`, `rail.parquet`,
`admins.parquet` if present, and the segment inputs for any missing workers. It verifies
each part, combines the results and creates one transform with a new build ID.

The worker publishes by renaming a local directory. If a scheduler manages retries,
use the [Python stages](objects.md#use-the-same-stages-locally-and-on-workers) on
shared files or object storage. Their `assemble` operation rejects missing receipts
even if the checkpoint still has enough data to run conversion.
Checksums detect accidental changes. Run only trusted plans and code.

## Plan memory and disk

Start with [measured costs by area](large-areas.md). Allow space for inputs, both transforms,
both graphs and temporary files. The transform stages a complete candidate on the output filesystem and by default keeps
its work database there too. A failed conversion leaves existing files intact. Updating a
populated directory then replaces files one by one with the manifest last. Keep separate
directories when readers are active or a crash during replacement must be recoverable.

The writer image uses a pinned DuckDB wheel to sort one Parquet part at a time and pipe
its rows to the native writer. They run concurrently, so allow memory for both. DuckDB's
128 MB sort and read budget leaves room for the writer. Process memory can exceed that
budget. The tile volume needs space for sort spill and native working files. The writer stages
those files alongside any existing graph until the stream and [time diagnostics](routing-evidence.md#find-the-original-segment-for-a-rejected-time)
succeed. Use a separate volume for a candidate build since later tile construction can
still fail. Check both filesystems, including Docker Desktop's disk limit.

- In the TOML, put `setup = ["SET memory_limit = '8GB'", "SET threads = 4"]` before the first
  source to limit DuckDB. The Rust workers use additional memory. On Linux,
  `taskset -c 0-3 uv run ...` also limits the workers if those four cores are available.
- `THREADS=4` limits tile construction threads. `TILE_MEMORY=18g` caps the tile builder
  container. By default it has no additional cap. A low cap can terminate the build.
  Leave room for the running service and other workloads.

## Test a candidate and roll back

These Bash commands use the two transforms above and ports 8191 and 8192 on loopback.
Choose unused ports and fresh project names. Replace the coordinates, limits and expected
segment IDs with known trips for your own data.

```bash
export THREADS=2 TILE_MEMORY=1g TIMEZONES=0  # change to 1 for preloaded time zones
LOAD=./build/blue PORT=8191 docker compose -p ov-blue up -d --no-build --pull never
LOAD=./build/green PORT=8192 docker compose -p ov-green up -d --no-build --pull never

blue=http://127.0.0.1:8191
green=http://127.0.0.1:8192
trip=(10.002 1.00 10.002 1.01)
uv run --offline --locked python examples/smoke.py "$blue" build/blue "${trip[@]}" --max-km 2 --expect west
uv run --offline --locked python examples/smoke.py "$green" build/green "${trip[@]}" --max-km 3 --expect east
uv run --offline --locked python examples/smoke.py "$green" build/green "${trip[@]}" --max-km 2 --expect west --mode pedestrian
```

Wait for all three checks to print `OK`. The drive switches from west to east and the walk
still goes west. [The check](../examples/smoke.py) verifies the tile and way map IDs through
a real route, looks for the selected segment and checks distance. It fails if either endpoint
snaps more than 100 m away. Adjust with `--max-snap-m`. If startup is still underway, check
`docker compose -p ov-green logs` and retry. Leave clients on blue if a check fails.

Switch the service URL and way map together in the client. For the CLI, keep both options
in a single array. Roll back by selecting the blue pair again.

```bash
active=(--url "$green" --way-map build/green/way_map.parquet)
uv run --offline --locked overture-valhalla route "${trip[@]}" "${active[@]}"

active=(--url "$blue" --way-map build/blue/way_map.parquet)
uv run --offline --locked overture-valhalla route "${trip[@]}" "${active[@]}"
```

Keep both services until you are happy with the switch. Use `docker compose -p ov-green down`
to retire green after this rehearsal. Adding `-v` deletes its tile volume. Keep the old inputs
and build record as long as you might need to reproduce them.

## Valhalla compatibility

Use a numbered release and keep the writer and service on the same version. The default is
3.9.3. To select another tested release, set `VALHALLA_VERSION` in the shell before running
the CLI and Compose. For example, to use 3.9.2 from source, run

```bash
unset OV_BUILDER_IMAGE
export VALHALLA_VERSION=3.9.2
uv run overture-valhalla demo --out build/demo-392
```

Valhalla's [release policy](https://valhalla.github.io/valhalla/contributing/releasing/)
describes compatibility for the HTTP API, C++ library and datasets, with release branches
for each major and minor version. Backports are discretionary. The policy gives no fixed
long-term support window. The [writer](../docker/writer.cc) also depends on the intermediate
files between Valhalla's build stages. These use internal structs. Compile against the exact
release and recheck routing behavior on every upgrade.

[CI](../.github/workflows/tests.yml) runs the Docker suite separately for each supported
release. It builds real tiles, runs the matching stock service and checks routes, segment IDs
and rules. For older patches in the default release series, the closure test also reuses the
tiles, config and ID map with the default service and checks driving and walking. This checks
one upgrade path. Rebuild and run your own trips before switching a deployment.

### Can a newer service reuse my tiles?

Valhalla describes patch datasets as compatible and minor datasets as forward-compatible.
A major change carries no compatibility guarantee. The [3.9.3 graph reader](https://github.com/valhalla/valhalla/blob/3.9.3/src/baldr/graphtile.cc#L333-L336)
checks the major number and logs a warning on mismatch. The absence of a warning says little
about whether a particular route will behave the same way.

For a small check, we used stock 3.8.3 and 3.9.3 to build the same
[Liechtenstein extract](https://github.com/valhalla/valhalla/blob/3.9.3/test/data/liechtenstein-latest.osm.pbf).
Each service used its own config and read both sets of finished tiles. Driving and walking from
`9.5214, 47.1393` to `9.5098, 47.1665` returned identical geometry, distance and time per mode
in all four pairings. This example does not exercise timed restrictions or establish support
for using 3.8.3 to build tiles from Overture.

## Test a new Valhalla release

1. Choose a numbered upstream release. Check the published digest with
   `docker buildx imagetools inspect ghcr.io/valhalla/valhalla:VERSION`. Add the pinned
   stage in [Dockerfile](../docker/Dockerfile), the release to `SUPPORTED` in
   [runtime.py](../src/overture_valhalla/runtime.py) and the same entry in the CI matrix.
   The last entry is the Python default. Keep the Dockerfile and Compose defaults in sync.
2. Unset `OV_BUILDER_IMAGE`, set `export VALHALLA_VERSION=VERSION` and run
   `uv run --locked pytest -q` with Docker running. Check the headers, build stages,
   service configuration, signs, trace responses and bundled licenses. Review the
   [current findings](findings.md) and investigate changed expectations. A successful
   compile alone missed [timed rule changes in 3.8.3](findings.md#valhalla-versions).
3. Test a fresh project alongside the previous version with known trips. Update the
   supported releases in the README and [coverage notes](what-works.md), plus examples
   for the default. The published writer follows the default release.

Dependabot groups monthly updates for Python dependencies, Rust crates and GitHub Actions. Each pinned
Valhalla stage is a separate supported release, so we review engine changes manually.
