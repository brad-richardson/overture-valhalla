# Roadmap

The aim is to make it easy to route on data in the Overture schema and to see how a change to
that data affects a trip. We build tiles for unmodified Valhalla directly from the data, without
an OSM conversion step.

You can already [fetch a country and draw a route on a map](../README.md#try-it),
[add your own roads or closures](input.md) and [compare two releases](findings.md#release-check).
See [what works today](#what-works-today) for examples and the [attribution guide](licenses.md)
for sharing routes and tiles.

## Milestone progress

A complete build runs on one machine. Larger jobs can distribute conversion. Preparation,
resolution of turns and signs, and native tile construction each still run on a single host.

| Milestone | Available today | Next check |
|---|---|---|
| 1. Reproducibility | Verified downloads, tile replay and routing diagnostics | Complete for the current scope |
| 2. Parquet | Typed tables, streamed native input and HTTP lookups | Complete for the current scope |
| 3. Recovery | Local retries and disk-backed resolution | Measure transfers on a live object store |
| 4. Scale | Regional benchmarks and a PySpark example | Compare a larger job on one host and an existing cluster |

Checked items have shipped. Open items include experiments whose outcomes will guide later work.

### 1. Make a result easy to explain and repeat

- [x] Check the requested release and area before [reusing a download](input.md#reusing-a-download).
- [x] Choose [tied infrastructure points](input.md#tied-infrastructure-points) deterministically
  and distinguish conflicting access tags from identical duplicates. Check changes in
  file boundaries, worker count and row order.
- [x] Separate [Overture observations, converter decisions and Valhalla behavior](routing-evidence.md).
- [x] Verify each cached layer against the checksum recorded at download.
- [x] Include original source and segment IDs in the [report of rejected time rules](routing-evidence.md#find-the-original-segment-for-a-rejected-time).
- [x] [Replay native tile construction](runbook.md#check-tile-reproducibility) on a frozen transform
  and compare tile bytes and routes across worker counts.
- [x] Check the [OSM comparison for timed turns](routing-evidence.md#timed-turns-through-an-intermediate-road)
  and test overlapping restrictions, conditional speed windows and signs near tile boundaries.

### 2. Use compressed Parquet between stages

- [x] Store prepared segments, conversion tables, the sorted way map and skip report in Zstd Parquet.
- [x] Use explicit way IDs and shape indexes. Keep temporary text conversion inside the
  [tile image](runbook.md#choose-a-tile-writer) and test each supported Valhalla version.
- [x] Compare local lookup row groups for [sorted and shuffled maps in London](https://github.com/brad-richardson/overture-valhalla/pull/52).
- [x] [Measure temporary disk and memory use](large-areas.md#streaming-native-input)
  and pipe the sorted rows directly into the native writer.
- [x] Measure [remote row group reads](large-areas.md#remote-way-map-lookups) for
  single routes and bulk comparisons on sorted and shuffled maps.

The intermediate format remains private. Changes must preserve ways, shapes, access rules,
turns, signs and segment lookups even when workers finish in a different order.

### 3. Resume builds and move work between machines

- [x] [Prepare a checkpoint and retry individual parts](runbook.md#retry-individual-parts).
  Verify the inputs and results before publishing one manifest.
- [x] Move immutable inputs and results through an optional [S3-compatible store](objects.md).
  The local path needs no cloud account.
- [x] [Reduce memory and repeated reads](large-areas.md#preparation-and-assembly) by writing
  worker inputs directly and assembling the way map in ID order without a global sort.
- [x] [Resolve cross-part turns, branches and signs](large-areas.md#resolving-turns-and-signs)
  in small groups with disk space for larger joins and sorts.
- [ ] Measure transfer cost, duplicate uploads and cleanup on a live object store.

### 4. Measure where more parallelism helps

- [x] Compare one host with three independent GitHub-hosted workers on
  [London and Massachusetts](large-areas.md#when-to-use-separate-workers). The
  [benchmark](../.github/workflows/benchmark-parts.yml) checks schemas, rows including duplicates,
  and coverage, and reports elapsed time including queueing and transfers.
- [x] Run the [optional PySpark example](objects.md#use-an-existing-spark-cluster) locally with
  an S3 emulator. Only part references return to the driver.
- [x] [Compare a standalone Rust worker with Python](large-areas.md#comparing-python-and-rust-workers)
  on London and Massachusetts, including all typed rows, build costs and 800 fixed trips.
- [ ] Check packaged worker builds across platforms and a wider range of inputs before
  deciding whether to replace the Python worker.
- [ ] Compare one host with an existing cluster on a larger extract, including startup and transfers.
  Track preparation as part count grows, uneven worker times, native memory, scratch space,
  bytes transferred and retry cost.
- [x] [Check connectivity across part boundaries](../tests/test_boundaries.py) with the same
  signed exit and truck restriction in one part and four parts after a retry.
- [ ] Budget for native construction before a worldwide trial. Independent regional graphs
  remain useful for validation.

## What works today

### Know what changed

If a trip takes longer, did it follow a different road? Did a speed limit change? Can we still
make the trip at all?

The [comparison reports](findings.md#release-check) now separate reachability, travel time,
distance and route shape. The [known-answer checks](findings.md#trips-with-a-known-answer)
require a detour to reach its destination, and the [build summary](input.md) distinguishes
overlay edits that changed the data from those that had no effect. A
[build ID](input.md#keeping-tiles-and-segment-ids-together) ties the tiles to the file used
to look up segment IDs. [Reports](compare.md) include both build IDs and highlight differences
in input coverage, settings and software versions.

[Investigate a changed route](compare.md#investigate-a-changed-route) shows how to find the first
different segment and check which rules changed. Shared geometry can help identify a split or
join when segment IDs change. Matching roads after a geometry edit remains an open question.

The [connector experiment](findings.md#test-the-check-with-disconnected-roads) compares a build
with itself, then disconnects roads to check that the report detects the change.

### Try a change on the map

The [street closure demo](closure-demo.md) now shows four routes on one block. A driver takes a
detour while a pedestrian still uses the street. Select the street to inspect the rule that changed.

The [local route explorer](explore.md) lets you pick two points, switch modes and compare routes
on your own builds. Select a road to inspect its source, segment ID, speed and access rules.

### Check a dataset before publishing it

The [monthly check](../checks/release.py) compares 2,000 fixed trips in five cities on two
published Overture releases. The [comparison command](compare.md) runs the same checks on two
local configurations and a trip CSV. It can rerun a single trip by ID. The Markdown summary and
JSON report let you check where each trip actually started and ended.

The [known-answer cases](cases.md) cover turns, vehicle restrictions and trips at specific
local times in Boston, London and Nairobi. We welcome cases from other places.

### Run repeatable builds

The [runbook](runbook.md) covers choosing a prebuilt tile writer, preparing offline inputs,
setting resource limits and testing a new Valhalla release. Use the [measurements by area](large-areas.md)
to estimate memory and disk space. The [deployment example](runbook.md#test-a-candidate-and-roll-back)
checks a candidate on a second port and keeps the previous build available for rollback.

## Longer-term work

- Join a new road to an existing segment between its connectors while keeping bridges and
  other grade-separated crossings apart.
- Explore [extension fields](https://github.com/OvertureMaps/schema/pull/655) for additional
  routing attributes, local-language names and country-specific access defaults.
- Use the [measurements for Germany and the US](large-areas.md) to plan a worldwide build.
  Explore updates that can reuse existing tiles.
- Work with upstream projects on a documented, versioned input to Valhalla's `constructedges`
  stage and on returning original segment IDs directly in routes.
