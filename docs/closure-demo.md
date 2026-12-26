# What happens when one street closes?

Two people make the same trip, one driving and one walking. The west side of the block closes
to motor vehicles. Which routes change?

From a [source checkout](../README.md#try-it) with Docker running, run

```bash
uv run overture-valhalla demo
```

The first run needs internet access to download dependencies and build the tile writer. The demo
creates four synthetic roads in the Overture schema, builds tiles twice and asks Valhalla for
directions on each network. It removes the temporary services and tile volumes when it finishes.

Open **`build/closure-demo/index.html`** in a browser. You can share just that file. It contains the
four saved routes and works offline.

![Driving before and after the restriction. The route switches from the west side to the east side of the block.](closure-demo.png)

1. In **Driving**, select **East**. The driver now takes the longer route around the block to get to B.
   The segment IDs under each map show which streets the driver took.
2. Switch to **Walking**. Both routes use the west side, with the same distance and travel time.
3. Select **West** and expand **Overlay row from closure.parquet**. The restriction applies to
   `motor_vehicle`, so people can still walk through.

## Reuse the example

Look in `build/closure-demo/`. Both configurations read the same four roads from `roads.parquet`.
The only addition in `after.toml` is the [overlay](input.md) with the rule for segment `west`.

```toml
[[source]]
name = "closure"
type = "overlay"
path = "closure.parquet"
```

To check the change yourself, run the normal build command from the repository root.

```bash
uv run overture-valhalla build build/closure-demo/after.toml --out build/check-closure
```

Look for `changed by closure` in the summary. Exactly one road should change. To build without
the closure, use `before.toml`. Each build gets its own [manifest](input.md#keeping-tiles-and-segment-ids-together).

The page is a snapshot. Editing a file won't change the routes on the page. To generate a fresh
copy of the original example, use `uv run overture-valhalla demo --out build/another-demo`.
Choose a new folder each time so any edits you've made are safe.
