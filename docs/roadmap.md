# Roadmap

The aim is to make it easy to route on data in the Overture schema and to see how a change to
that data affects a trip. We build tiles for unmodified Valhalla directly from the data, without
an OSM conversion step.

You can already [fetch a country and draw a route on a map](../README.md#try-it),
[add your own roads or closures](input.md) and [compare two releases](findings.md#release-check).
The [attribution guide](licenses.md) covers sharing routes and tiles.

Here's what we'd like to make easier next, in roughly the order we plan to work on it.

## Know what changed

If a trip takes longer, did it follow a different road? Did a speed limit change? Can we still
make the trip at all?

The [comparison reports](findings.md#release-check) now separate reachability, travel time,
distance and route shape. The [known-answer checks](findings.md#trips-with-a-known-answer)
require a detour to reach its destination, and the [build summary](input.md) distinguishes
overlay edits that changed the data from those that had no effect. A
[build ID](input.md#keeping-tiles-and-segment-ids-together) ties the tiles to the file used
to look up segment IDs.

Next we'd like to make each result easy to verify.

- Include build IDs in comparison reports and make it easy to spot changes in input coverage,
  settings and software versions.
- Show which roads and rules changed where two routes diverge. Account for segments that
  get split or joined between releases.
- Make the [connector experiment](findings.md#release-check) easy to repeat. Compare a build
  with itself, then deliberately disconnect a road and see which trips change.

## Try a change on the map

Turn the [street closure test](../tests/test_tiles.py#L113-L120) into a small, self-contained example.
Close one street to motor vehicles. A driver should take a detour, a pedestrian should still use the street, and
removing the closure should restore the original routes.

- Package the example and a prebuilt tile writer so the first run takes fewer steps.
- Extend the map from `route --map` to let you pick two points, switch travel modes and compare
  the routes before and after an edit.
- Select a road to see its original segment ID, the applicable rules and any defaults used in
  the build. Make it easy to try the same steps on [another area](../README.md#another-area).

## Check a dataset before publishing it

The [monthly check](../checks/release.py) compares 2,000 fixed trips in five cities on two
published Overture releases. We'd like the same check to work on a candidate release, a local
extract or a network with your own changes.

- Accept two build configurations and a set of trips. Let someone rerun a single trip by ID.
- Save a short report for people and machine-readable results for automated checks. Include
  the points requested and where the routes actually started and ended.
- Add cases for turns, vehicle restrictions and trips at specific local times. Extend coverage
  to more regions and publish instructions for contributing a case.

## Run repeatable builds

- Document how to prepare inputs for an offline build, set resource limits and estimate
  [memory and disk space](large-areas.md).
- Test a new build before switching to it and keep the previous one available for rollback.
- Document how to test and support a new Valhalla version.

## Longer-term work

- Join a new road to an existing segment between its connectors while keeping bridges and
  other grade-separated crossings apart.
- Explore [extension fields](https://github.com/OvertureMaps/schema/pull/655) for additional
  routing attributes, local-language names and country-specific access defaults.
- Use the [measurements for Germany and the US](large-areas.md) to plan a worldwide build.
  Explore updates that can reuse existing tiles.
- Work with upstream projects on a documented, versioned input to Valhalla's `constructedges`
  stage and on returning original segment IDs directly in routes.
