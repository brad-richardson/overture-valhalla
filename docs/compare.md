# Check a change before publishing

Run the same trips against two [build configurations](input.md). You can compare releases,
a local candidate extract and a published one, or a network with and without an overlay.
The command builds both networks and runs stock Valhalla on each in turn. You need Docker
and a [source checkout](../README.md#try-it). Use trusted configurations since they can run SQL.

## Try the example

First run the [closure demo](closure-demo.md) once to create the two configurations. Then run

```bash
uv run overture-valhalla compare build/closure-demo/before.toml build/closure-demo/after.toml \
  examples/closure-trips.csv --report-only
```

Look in `build/comparison/report.md`. The driver takes a longer route and the pedestrian keeps
the same route. The table at the end identifies the two builds and the one overlay that changed.
This deliberate detour crosses the review threshold, so the example uses `--report-only`.

To investigate one trip, use its ID and a fresh output directory.

```bash
uv run overture-valhalla compare build/closure-demo/before.toml build/closure-demo/after.toml \
  examples/closure-trips.csv --trip walk --out build/walk
```

The Markdown report for a single trip also shows requested and routed coordinates side by side,
including the distance each endpoint moved.

## Check the source rules

Both local comparisons and monthly release checks show [access counts](input.md#source-access-checks)
for each segment source, including unchanged counts. Sources match by config position
and name. A dash means a measurement is unavailable. Trip alarms ignore these counts.

For example, inspect `areas.boston.after.sources[0].access.examples` in the monthly
`report.json` and look up one of the IDs in that release's `segments.parquet`.
Local reports use `local` as the area. Keep the selection and column projection
fixed and compare the total roads as well as each pattern. A drop can reflect
a boundary change, a missing column or a split road.

## Check an inference

Copy a configuration alongside the original so its relative paths still work.
Set `infer_roundabouts = true` before the first `[[source]]` in one copy and
`false` in the other. Run the same trips on both. The Markdown report shows
the setting and [interpretation counts](input.md#consumer-interpretations) even
when they agree. The JSON includes each build's `coverage.inferences_by_reason`.
Trip thresholds still apply only to routing results.

To inspect a particular trip, join its reported segment IDs to the corresponding
`before/inferences.parquet` or `after/inferences.parquet` in the local output.
A matching segment tells you where to investigate. It does not establish that
the interpretation caused a route change.

## Supply your own trips

Use UTF-8 CSV with these column names. Coordinates are longitude first in decimal degrees.

```csv
id,mode,from_lon,from_lat,to_lon,to_lat,depart
weekday,auto,-71.098,42.356,-71.085,42.359,2026-11-16T08:30
walk,pedestrian,-71.098,42.356,-71.085,42.359,
```

- Give each trip a unique ID. Modes are `auto`, `truck`, `bus`, `bicycle` and `pedestrian`.
- Omit the entire `depart` column or leave individual cells empty for trips without a time.
  A departure is local time at the start in `YYYY-MM-DDTHH:MM` format. If any trip has a
  departure, both tile builds download time zone boundaries. Allow network access for this step.
- Pick endpoints inside both extracts. Leave room for detours beyond the direct route.
  You can also use one of the [fixed trip sets](../checks/trips) with a matching area.
- Use `--out` to choose a new directory for each run. It holds both sets of intermediate files,
  including [build manifests](input.md#keeping-tiles-and-segment-ids-together). The temporary
  containers and tile volumes are removed after routing.

## Read the results

The command writes a short Markdown report and `report.json`. The [monthly release check](findings.md#release-check)
uses the same format and thresholds. Each entry in `areas` (called `local` for the CLI) contains
build details, a summary per mode and every trip. For example, to see changes to route shapes, run

```bash
jq '.areas.local.trips[] | select(.shape_changed) | {id, before, after}' build/comparison/report.json
```

In each trip, `start` and `end` are the points requested. Each of `before` and `after` is
either null for no route or contains the actual first and last coordinates of the returned line,
their offsets from the requested points in meters, travel time in seconds, length in kilometers
and segment IDs in order. Check large offsets before interpreting a shorter trip as an improvement.
A change in shape can be as small as one extra vertex. Observations describe differences along
the routes and can suggest where to investigate. A trip that fails on both builds counts as
`neither` and deserves a separate look.

### Exit status

| Code | Meaning |
|---|---|
| 0 | Checks completed within the alarm thresholds or you chose `--report-only`. |
| 1 | More than 2% of trips for a mode became unreachable or more than 5% became slower by both 10% and 60 seconds. |
| 2 | Invalid arguments, invalid inputs or a build or service error. |

Only selected trips count toward thresholds. An individual rerun can therefore trigger a review
even when the full dataset passes. Both reports are written before a threshold failure.
Treat reports as sensitive if the trip endpoints or source names are private.

## Investigate a changed route

Start at the first different segment shown for a slower trip in Markdown. In JSON,
`divergence` removes the common start and end of the two segment sequences. Its `index`
is zero-based, and `before` and `after` keep the remaining IDs in travel order, including
repeat visits. An empty list on one side means the other route added a stretch there.
If the sequences agree or a route is missing, `divergence` is null.

A change in IDs alone does not establish a detour. When an ID is missing from the other build,
`line_matches` lists pairs of IDs with shared geometry if the other roads together cover the
whole missing line. This can reveal splits, joins and renames. Meeting at a corner is insufficient.
Exact line coverage can miss a real match after a small coordinate edit. Coincident roads such
as stacked decks can match even though vehicles cannot move between them.

For changed IDs, the report compares rule summaries only on one-to-one matches with the same
extent in both directions. Otherwise a change in average speed could simply reflect a longer
segment. For retained IDs, summaries describe the entire segment on each build. Always check
the relevant part of a road when its geometry changes. The [local explorer](explore.md) helps
inspect the inputs. Crossing a review threshold is independent of finding a possible explanation.
