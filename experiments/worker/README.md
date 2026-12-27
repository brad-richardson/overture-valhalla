# Standalone worker study

This branch freezes an experiment against d4e6794. Use fresh directories and trusted
local inputs. The Python package, CLI and normal build are unchanged. Do not mix these
results with production caches. The ordinary coordinator accepts experimental parts
and can assemble them without identifying Rust in the final manifest. The benchmark
adds the worker digest to its own experimental manifest.

## Repeat on Linux

Use this branch, uv, a Rust toolchain (tested with 1.101.0), taskset and GNU time.
From the repository root, start with any valid build config, or generate one from
the [London release check](../../checks/regions.toml) in a clean checkout.

```sh
cargo build --release --locked --manifest-path experiments/worker/Cargo.toml
PYTHONPATH=checks uv run --locked python -c '
import release
from overture_valhalla.releases import pick
print(release.write_config(release.fetch(pick(), "london"), "london"))
'
```

Use the printed path in place of CONFIG and choose four available CPUs. The study
used London 2026-12-16.0 and Massachusetts 2026-11-18.0. Set the release in place
of `pick()` if it is still online or use a local config for archived sources.
Use the four standard layers without overlays.

```sh
taskset -c 0-3 uv run --locked overture-valhalla prepare CONFIG --out build/plan
taskset -c 0-3 uv run --locked python experiments/worker/benchmark.py build/plan build/trial \
    --trips checks/trips/london.csv
```

Omit `--trips` to skip Docker. Otherwise the harness builds and serves each result,
then compares reachability, travel time, length, shapes and traced way IDs. Its
readiness timer includes container and service startup. The study measured only
`build_tiles.sh` inside the writer container with four threads, memory-backed tile
storage, time zones and the optional sign pass off.

The first test runs one process per part serially, reporting total seconds and the
largest process RSS in KiB. Each parallel test then starts with no cached output.
Python uses ordinary local resume. Rust runs one binary per part before verified
Python assembly. We compare schemas, counts and typed multiset differences at both
stages. Different file encoding, row order and new build IDs are expected.

## Run a single worker

```sh
experiments/worker/target/release/ov-worker build/plan 0 build/isolated
```

The binary needs only the plan, completion marker and selected input shard.
It checks the plan and shard digests and Python source revision, then sorts row
references in memory and writes ten Zstd Parquet tables plus a receipt. It holds
one entire shard in memory and assumes the schema used in the experiment. The
harness also checks package versions. Use a fresh cache for each trial.

## Exercise small inputs

```sh
uv run --locked python experiments/worker/fixtures.py -q tests/test_build.py \
    tests/test_connectors.py tests/test_signs.py tests/test_checkpoint.py \
    --deselect tests/test_build.py::test_connectors_that_hash_the_same_are_hashed_again
```

The fixture runner compares each successful in-process conversion with Rust before
continuing with Python output. It serializes the test pool and excludes Docker tests.
The deselected collision test changes Python's node ID boundary from 2⁶² to 4.
Running it through both workers produces two different shape node IDs because
the compiled worker keeps the production boundary. Run it normally with pytest.

These comparisons cover the measured inputs. In particular, sorting US route
references with non-ASCII digits can differ from Python. Geometry fractions also
depend on floating-point behavior. Repeat exact checks before considering another
platform or input release. The worker duplicates conversion rules, so this branch
is intended for evaluation only.
