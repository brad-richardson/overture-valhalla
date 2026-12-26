# Explore routes on a local map

Choose two points on the roads in your build. Run the trip on a second build to see how
a change affects the route, then select a road to compare its rules.

## Start with a street closure

From a [source checkout](../README.md#try-it) with Docker running, make the
[closure demo](closure-demo.md) once. Skip the first command if you already have it.

```bash
uv run overture-valhalla demo
uv run overture-valhalla explore build/closure-demo/before build/closure-demo/after
```

Open the local URL printed in the terminal. The explorer builds temporary tiles, starts
a Valhalla service for each network and draws the roads from the same inputs as the tile
writer. It uses no external map service. The first run needs internet access to download
dependencies and build the writer.

1. Click the south road near its west end, then the north road near its west end.
   Or enter `10.002, 1` for A and `10.002, 1.01` for B and click **Route**.
2. The solid blue line shows the route before the closure. The dashed green line shows
   the detour. Select the west road. It allows driving in both directions before the
   change and closes to cars afterward.
3. Switch to **Walking**. Both trips take the west road. Try **Swap A & B** or **New trip**.
4. Press Ctrl+C in the terminal to stop the explorer and remove its temporary containers
   and tile volumes. Your build folders stay in place.

## Try your own area

Run `uv run overture-valhalla explore` with no arguments to explore the default `build/`
folder after [building Luxembourg](../README.md#route-on-overture-data). You can start with
`6.1296, 49.6117` and `6.1339, 49.5999`. Enter longitude first. Drag to pan and scroll or
use the zoom buttons to see more detail. **Fit** shows the full area.

To compare an [overlay](input.md) with the original build, keep the two builds in separate
folders. For example, copy `data/lu.toml` to `data/edited.toml`, add the overlay there and run

```bash
uv run overture-valhalla build data/edited.toml --out build/edited
uv run overture-valhalla explore build build/edited
```

The **Roads** menu switches which network is drawn beneath both routes. Select **Inspect roads**
to check any visible road, even one a route avoided. You can also pick an ID from a trip's segment
list. The explorer matches original segment IDs between builds. If an ID disappears, check whether
the road was split, renamed or left out of the new build.

## What the map shows

- The markers are the points you requested. The route lines start and end where Valhalla
  placed the trip on the network. Build IDs tie each route to its own segment map.
- The inspector shows the source and percentage interval of each piece of the selected segment.
  Forward follows its stored geometry. Access, speed inputs, size limits and counts of turn
  restrictions come from the files given to the tile writer. A default road speed applies
  where the build has no explicit speed. Valhalla can adjust costs later.
- Trips have no departure time. The inspector lists time rules for context. They are inactive
  on these routes. A turn count alone cannot tell you why Valhalla chose a particular path.
- This is a local development tool for small extracts. It holds roads in memory and draws
  up to 2,500 pieces in a view, prioritizing major roads. Zoom in for side streets. Leave
  the build files unchanged while the explorer is running.
- Only the local machine can connect at `127.0.0.1`. Set `--port 9000` for a fixed port.
  For a single route that you can open later, use [`route --map`](../README.md#route-on-overture-data).
