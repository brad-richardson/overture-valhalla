# Prebuilt conversion worker trial

The experiment targets private format 3 and routing rules 1. Production conversion
continues to use Python. Use trusted local inputs and a fresh cache per comparison.
The trial builds a Linux wheel for the current architecture. Nothing gets published.

## Build and install on Linux

Run these commands from the repository root. Only the build step needs Rust.
The [workflow](../../.github/workflows/portable-worker.yml) runs this trial on Ubuntu
24.04 x86-64 and ARM64. The wheel targets its build environment. It has no
manylinux compatibility guarantee.

```sh
uvx --from maturin==1.17.1 maturin build --compatibility linux --locked --release \
    --manifest-path experiments/worker/Cargo.toml -o build/wheels
uv sync --locked
uv pip install --no-index build/wheels/*.whl
. .venv/bin/activate
```

A consumer needs just the matching wheel and Python 3.11 or newer to install it.
Use the installed CLI or call the Python function from the same virtual environment.
Both launch the same binary. Each invocation reads a sealed plan and one segment
shard, sorts that shard in memory and writes nine Zstd Parquet files and a receipt
with the binary version and SHA-256 digest. It refuses to overwrite an existing part.

```sh
ov-worker build/plan 0 build/cli-cache
python -c '
from pathlib import Path
from ov_worker import convert_part
convert_part(Path("build/plan"), 0, Path("build/python-cache"))
'
```

## Test the installed wheel

```sh
PYTHONPATH=tests python -m pytest -q experiments/worker/cases.py
python experiments/worker/fixtures.py -q tests/test_build.py tests/test_connectors.py \
    tests/test_signs.py tests/test_checkpoint.py \
    --deselect tests/test_build.py::test_connectors_that_hash_the_same_are_hashed_again
```

The first command assembles parts completed in reverse order across a signed exit and
a truck ban. It checks close rule boundaries, a repeated coordinate, connector placement,
Unicode route ordering and corrupt inputs. The second compares successful in-process
conversions with the reference fixtures. It serializes the pool and excludes Docker
tests. The deselected test changes the Python node ID boundary from 2⁶² to 4 while the
binary keeps the production boundary. Ordinary pytest covers that case.

## Compare a release

Use a local config, or generate one from a [release check](../../checks/regions.toml).

```sh
PYTHONPATH=checks python -c '
import release
from overture_valhalla.releases import pick
print(release.write_config(release.fetch(pick(), "london"), "london"))
'
```

Set CONFIG to the printed path and select four available CPUs. The benchmark needs
GNU time and taskset. Omit `--trips` to skip Docker.

```sh
taskset -c 0-3 overture-valhalla prepare "$CONFIG" --out build/plan
taskset -c 0-3 python experiments/worker/benchmark.py build/plan build/trial \
    --trips checks/trips/london.csv
```

Serial measurements include one fresh process per part on a single CPU and report
the largest process RSS. Parallel measurements start with no converted parts.
Python uses normal local resume. Rust runs one binary per part before verified
Python assembly. Both stages report total compressed Parquet bytes. The comparison
checks metadata, inventory, typed schemas and rows including duplicates. Encoding,
physical order and fresh build IDs may differ. With `--trips`, the harness builds
and serves each result and compares reachability, time, length, shapes and traced
way IDs. The readiness timer includes container and service startup.

The trial duplicates conversion rules, assumes a prepared schema and uses Unicode
16 digit tables matching Python 3.14. Repeat the comparison before relying on
another Python version, platform or release. This branch stays experimental.
