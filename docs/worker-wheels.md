# Install the CLI and conversion worker

One wheel contains the Python API, CLI, Rust converter, HTML templates and Docker
build files. You need Python 3.11 or later. Docker is needed for tile construction
and routing. Converting a part requires neither Docker nor a Rust compiler.

## Install a tested wheel

1. Open a successful **main** run of [Package wheels](https://github.com/brad-richardson/overture-valhalla/actions/workflows/worker-wheels.yml).
   Match the commit when using a checkout. Maintainers can rerun the workflow on
   a trusted ref if the artifacts have expired.
2. Download and unzip `overture-valhalla-<system>-<architecture>-<commit>` for
   your platform. Choose `Linux-X64` or `Linux-ARM64` with glibc 2.17 or newer,
   or `macOS-ARM64` for Apple silicon. Put the single wheel in `build/wheels/`.
3. With [uv](https://docs.astral.sh/uv/) and Docker running, try the demo from
   any directory containing that wheel.

```bash
uvx --from build/wheels/*.whl overture-valhalla demo
```

For a Python project, install the same wheel in its environment with
`uv pip install build/wheels/*.whl` or `python -m pip install build/wheels/*.whl`.
On a cluster, use wheels from the same build for the driver and executors.
Keep the Python and dependency versions identical. The installed package looks up
its own converter. No separate binary needs to be on the shell search path.

## Follow the repository examples with a wheel

To use the [quickstart](../README.md#try-it) commands from a matching checkout
without a Rust toolchain, set up the locked environment once.

```bash
uv sync --locked --no-install-project
uv pip install --no-index --no-deps build/wheels/*.whl
export UV_NO_SYNC=1
uv run overture-valhalla --help
```

Use `UV_NO_SYNC=1` in that shell to keep `uv run` from replacing the wheel with
a source build. Repeat the installation after changing revisions. Use
`unset UV_NO_SYNC` to switch back to source development.

## Develop from a checkout

Install a current stable Rust toolchain and a C compiler. The first `uv run`
compiles the converter in release mode. Changes to Rust sources and the Cargo
manifest or lockfile trigger a rebuild.

```bash
uv sync --locked
uv run overture-valhalla --help
uv build --wheel -o build/wheels
```

For distribution use the [workflow](../.github/workflows/worker-wheels.yml),
which checks Linux compatibility and exercises each wheel on Python 3.11 and
3.14. The workflow uploads artifacts to the run. The project does not publish
these builds to PyPI.

Prefer the wheel or a checkout for installation. If pip builds from a source
archive, the CLI script can lose its executable bit. Use
`python -m overture_valhalla` in that environment.

## Upgrading from the two-package trial

Use a fresh environment or uninstall the separate `ov-worker` package. Remove
`--worker` from commands and the `worker=` argument from Python calls. Rust
handles every new conversion. Python still prepares inputs, verifies results,
resolves turns and signs, and assembles the build. Recreate checkpoints after
an upgrade. Completed transforms still work with their matching tiles.
