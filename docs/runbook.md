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

## Plan memory and disk

Start with [measured costs by area](large-areas.md). Allow space for inputs, both transforms,
both graphs and temporary files. The transform writes scratch data next to its output and
Valhalla works in the tile volume. Check both filesystems, including Docker Desktop's disk limit.

- In the TOML, put `setup = ["SET memory_limit = '8GB'", "SET threads = 4"]` before the first
  source to limit DuckDB. Python worker processes use additional memory. On Linux,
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

## Test a new Valhalla release

1. Choose a numbered upstream release. Check the published digest with
   `docker buildx imagetools inspect ghcr.io/valhalla/valhalla:VERSION`. Add the pinned
   `FROM` stage in [Dockerfile](../docker/Dockerfile) and the version to `kSupported` in
   [writer.cc](../docker/writer.cc). Review changes to the internal structs and build
   stages, sign handling, service configuration and `trace_attributes` response.
2. Unset `OV_BUILDER_IMAGE`. Set `export VALHALLA_VERSION=VERSION` to the release number and
   run `uv run --locked pytest -q`. Include the Docker tests and verify both licenses remain
   in the image. Test a fresh project alongside the previous release with known trips. Check
   the [current findings](findings.md) and investigate any changed expectations.
3. Add the version to the [CI matrix](../.github/workflows/tests.yml) and update the supported
   versions in the README and [coverage notes](what-works.md). When changing the default,
   update Compose, the Dockerfile, `compare.VERSION` and examples together. The published
   writer follows the default. Rebuild the tiles with the selected version.
