# Roadmap

The aim is to make it easy to route on data in the Overture schema and to see how a change to
that data affects a trip. We build tiles for unmodified Valhalla directly from the data, without
an OSM conversion step.

You can already [make a first route and draw it on a map](../README.md#try-it),
[add your own roads or closures](input.md) and [compare two releases](findings.md#release-check).
Here's what we'd like to make easier next, in roughly the order we plan to work on it.

## Know what changed

If a trip takes longer, did it follow a different road? Did a speed limit change? Can we still
make the trip at all?

- Report reachability, travel time, distance and route shape separately. Show which roads and
  rules changed along either route so a reader can investigate.
- Strengthen [trips with a known answer](../checks/expected.toml). For example, a test that a
  tall truck goes around a low bridge should show that it reached the other side.
- Keep a record of the inputs, settings and software versions for each build. Check that the
  tiles and the file used to look up segment IDs belong to the same build.
- Show which edits in an overlay changed the data, which had no effect and which IDs didn't match.

A useful check on the checks is to compare a build with itself, then deliberately disconnect a
road and see which trips change. We'd like to make that [experiment](findings.md#release-check)
easy to repeat.

## Try a change on the map

Start with a small, self-contained [example](../tests/test_tiles.py) of a street that closes to
motor vehicles. A driver should take a detour, a pedestrian should still use the street, and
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
- Build on the [Germany and US builds](findings.md#scale) to investigate worldwide coverage
  and updates without a full rebuild.
- Work with upstream projects on a documented, versioned input to Valhalla's `constructedges`
  stage and on returning original segment IDs directly in routes.
