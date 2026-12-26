# Roadmap

The aim is to make it easy to route on data in the Overture schema and to see how a change to
that data affects a trip. We build tiles for unmodified Valhalla directly from the data, without
an OSM conversion step.

You can already [fetch a country and draw a route on a map](../README.md#try-it),
[add your own roads or closures](input.md) and [compare two releases](findings.md#release-check).
The [attribution guide](licenses.md) covers sharing routes and tiles.

The first four milestones now have working examples. Longer-term directions follow below.

## Know what changed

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

## Try a change on the map

The [street closure demo](closure-demo.md) now shows four routes on one block. A driver takes a
detour while a pedestrian still uses the street. Select the street to inspect the rule that changed.

The [local route explorer](explore.md) lets you pick two points, switch modes and compare routes
on your own builds. Select a road to inspect its source, segment ID, speed and access rules.

## Check a dataset before publishing it

The [monthly dashboard](dashboard.md) compares 2,400 fixed trips in five cities and Luxembourg
on two published Overture releases. The [comparison command](compare.md) runs the same checks on two
local configurations and a trip CSV. It can rerun a single trip by ID. The Markdown summary and
JSON report let you check where each trip actually started and ended.

The [known-answer cases](cases.md) cover turns, vehicle restrictions and trips at specific
local times in Boston, London and Nairobi. We welcome cases from other places.

## Run repeatable builds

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
