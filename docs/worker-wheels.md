# Try the Rust converter

Python is the default. Pass `--worker rust` to `build`, `resume` or `convert-part` to
convert new parts with the optional native worker. Python still prepares the inputs,
checks receipts, reuses completed parts and resolves turns and signs. Use a new
parts directory to compare converters from scratch.

## Install a tested wheel

1. Find a successful **main** run of [Conversion worker wheels](https://github.com/brad-richardson/overture-valhalla/actions/workflows/worker-wheels.yml)
   matching your checkout. Use **Run workflow** on a trusted ref to rebuild expired artifacts.
2. Download and unzip the `ov-worker-<system>-<architecture>-<commit>` artifact for
   your machine. The targets are `Linux-X64`, `Linux-ARM64` (both glibc 2.17 or newer)
   and `macOS-ARM64` (Apple silicon). The same wheel is tested on Python 3.11 and 3.14.
3. From the checkout, install the wheel alongside the Python project. For example,
   put the wheel in `build/wheels/` and [download the Luxembourg data](../README.md#route-on-overture-data).

   ```bash
   uv sync --locked
   uv pip install --no-index --reinstall build/wheels/*.whl
   uv run --no-sync overture-valhalla build data/lu.toml --out build/lu-rust --worker rust
   ```

The wheel needs no Rust toolchain. Install it on each host that converts parts,
including Spark executors. A later `uv sync` can remove this separately installed
package. Reinstall it after syncing. The CLI checks the worker version and protocol
and stops on incompatibility. The executable inside the wheel is private.

## Build locally

With a current stable Rust toolchain and `uv`, build a wheel for this machine
and use the installation steps above.

```bash
uvx --from maturin==1.17.1 maturin build --release --locked \
  --manifest-path worker/Cargo.toml -o build/wheels
```

For portability across Linux distributions use the [workflow's Zig build and
manylinux check](../.github/workflows/worker-wheels.yml). The workflow compares
conversion output on fixtures and uploads wheels as run artifacts only.
