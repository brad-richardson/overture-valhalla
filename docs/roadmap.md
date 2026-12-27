# Roadmap

The aim is to make it easy to route on data in the Overture schema and to see how a change to
that data affects a trip. We build tiles for unmodified Valhalla directly from the data, without
an OSM conversion step.

You can already [fetch a country and draw a route on a map](../README.md#try-it),
[add your own roads or closures](input.md) and [compare two releases](findings.md#release-check).
The [attribution guide](licenses.md) covers sharing routes and tiles.

The first four milestones have working examples. See the [next milestones](#next-milestones)
for proposed work on data quality, compressed Parquet, recovery and scale.

## Next milestones

Keep a complete build easy to run on one machine with DuckDB, Python and the stock Valhalla
service. A larger pipeline should be able to run the same conversion in parts, retry work and
inspect the result before starting the native tile builder. The remaining work is listed in delivery order.

### 1. Make a result easy to explain and repeat

Available now are [download selection checks and deterministic point ties](input.md#reusing-a-download)
and a [record of rejected time rules](routing-evidence.md#find-the-original-segment-for-a-rejected-time)
in the tile manifest.

- Record which Overture release, area, source selections and options produced an extract. Detect
  a changed area or an incomplete cache before reusing it. Keep local files and SQL inputs useful.
- Make ties between infrastructure points deterministic. Report conflicting access values.
  Test changes in row order, input file boundaries and worker count.
- Track [routing evidence](routing-evidence.md) from the source through the converter and native
  writer to the route. Include the segment IDs behind time rules rejected by the writer.
  Keep upstream observations separate from what this tool does to handle them.

A contributor should be able to reproduce a finding on a small fixture and see which stage
changed the result. A successful workaround should leave the underlying finding visible.

### 2. Use compressed Parquet between stages

Prepared segments, the sorted way map and the skip report now use Zstd Parquet. The map and
skip report no longer pass through delimited text. The native writer still reads ordered TSVs.

- Give each way node an explicit way ID and shape index. Write typed, Zstd-compressed Parquet
  for the conversion tables. Keep original IDs as strings and preserve the build ID in
  `way_map.parquet` and `skipped.parquet`.
- Use the same table definitions for the writer adapter, comparison, explorer and trip generator.
  Keep any temporary text conversion local to the adapter for the pinned Valhalla version.
- Sort the lookup map by way ID and measure how many row groups a route reads. Measure bulk
  comparisons separately. Keep the private intermediate format free to change.

Reordering files or rows should leave the same ways, shapes, access rules, turns, signs and
segment lookups. Check the existing route examples on every supported Valhalla version before
retiring the old path. Compare time, memory and peak disk use as well as final size.

### 3. Resume builds and move work between machines

The [optional checkpoint](runbook.md#restart-after-input-preparation) lets a second process
restart from prepared inputs. Work files can use a separate scratch disk.

- Add per-part retries while keeping the default single-command build free of persistent caches.
- Save a plan with stable logical parts and ID ranges. Verify each completed part, then publish
  one manifest listing exactly the outputs to read. Keep the previous completed build usable.
- Let a second process finish the conversion from those files. Combine turn sequences, junction
  branches and sign labels before giving a complete graph to the native builder.

Interrupt a build, retry one part, and finish from a different directory with the original inputs
unavailable. Compare with an uninterrupted control. Reject changed plans and incomplete outputs.
Test reading an immutable set of objects without depending on a directory listing or rename.

### 4. Measure where more parallelism helps

Use the [regional measurements](large-areas.md) as a baseline. Track worker memory, native
memory, scratch space, bytes read and written, and the cost of a retry on a larger extract.
Check for uneven work on long roads and dense junctions. Publish compact validation results.

If distributing segment conversion helps, provide an optional example for existing Spark
pipelines. Workers can read prepared parts and return references to their outputs. The cluster
can then stop while one machine resolves the remaining rules and runs the multithreaded
Valhalla build. Keep the local path and its tests independent of Java and cloud accounts.

A worldwide trial needs enough room for native construction and checks across part boundaries.
Independent regional graphs remain useful for validation. Combining their files does not
establish worldwide connectivity.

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
