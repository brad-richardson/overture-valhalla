# Roadmap

Where this is going, as of December 2026. The aim is that anyone with data in the Overture schema can
route on an unmodified Valhalla, and that routing becomes a normal way to test that data.

Two things stay fixed. The Overture schema is the interface, and there is no OSM PBF step.

## Next

1. **Run the release check on GitHub.** It has only run on a desktop so far. The first scheduled run is
   on December 25.
2. **Report the access rule order to Overture.** The schema says how overlapping rules combine, but
   releases write some of them in an order that gives another result, such as trucks allowed the wrong
   way down one-way streets. [Findings](findings.md#overture-data) has what we saw.
3. **Generate connectors.** Segments join only where they share a connector id, which most people's own
   roads do not have. Propose them from shared end points, and leave crossings alone because one road may
   be a bridge.

## Later

- **A demo map.** Click two points, see the route and the Overture segments behind it.
- **Extension fields.** Let a column that is not in the schema yet, such as lanes or ferry travel time,
  feed a Valhalla attribute. This depends on how Overture settles extensions
  ([schema#655](https://github.com/OvertureMaps/schema/pull/655), a draft). A trial with it worked.
- **Admin areas** from Overture's divisions theme: driving side by country, border crossings and
  translated names. Today each build has one driving side.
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
