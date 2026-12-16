# Roadmap

Where this is going, as of December 2026. The aim is that anyone with data in the Overture schema can
route on an unmodified Valhalla, and that routing becomes a normal way to test that data.

Two things stay fixed. The Overture schema is the interface, and there is no OSM PBF step.

## Next

1. **Report the access rule order to Overture.** The schema says how overlapping rules combine, but
   releases write some of them in an order that gives another result, such as trucks allowed the wrong
   way down one-way streets. [Findings](findings.md#overture-data) has what we saw.

## Later

- **Join to an earlier source between its connectors.** `make_connectors` joins your roads to
  Overture's only where Overture already has a connector. Adding one to the earlier segment would join
  the rest.
- **A demo map.** Click two points, see the route and the Overture segments behind it.
- **Extension fields.** Let a column that is not in the schema yet, such as lanes or ferry travel time,
  feed a Valhalla attribute. This depends on how Overture settles extensions
  ([schema#655](https://github.com/OvertureMaps/schema/pull/655), a draft). A trial with it worked.
- **Names in the local language.** Valhalla picks a name's language from the country's default
  language, which Overture's divisions don't have yet, so translated names aren't used.
- **Per-country access defaults,** such as bikes on trunk roads in some countries. Valhalla's OSM
  build has a table of them. Here access comes only from the data.
- **Whole countries.** Texas is the largest area built so far. We estimate that the lower 48 states need
  one desktop and about 300 GB of disk. See [Scale](findings.md#scale).
- **A wider release check:** more cities, and trips at set times to cover timed rules.

## Longer term

- **A documented input format in Valhalla.** We write its internal structs, so every release has to be
  compiled against and tested. A versioned format at the `constructedges` stage would remove that, and
  would help anyone with data that is not OSM.
- **Original ids in Valhalla's routes,** without the second request we make now.
- **Schema additions that routing needs:** lanes and turn lanes, roundabouts and tolls first. Bike lanes
  and who a ferry carries matter too, but are a lower priority for now.
  See [what is missing](coverage.md#used-by-valhalla-missing-from-overture).
- **Routing checks before a release is published,** so that a broken join is found first by the people
  who can fix it.
- **Updates without a full rebuild.**

## Not planned

- Writing OSM PBF or any other OSM format.
- Changes to Valhalla that only this project would use.
