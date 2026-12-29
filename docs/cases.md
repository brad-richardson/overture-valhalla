# Check a trip with a known answer

The [case list](../checks/expected.toml) describes short trips where a road rule predicts a
specific result. The Nairobi cases cover a turn in both directions. In London, two trucks of
different weights approach the same weight limit and two cars approach a tunnel at different times.

From a [checkout with Docker and uv](../README.md#try-it), try one city or one case.

```bash
uv run python checks/expected.py --city nairobi
uv run python checks/expected.py --case "Cars detour during the Rotherhithe Tunnel closure"
```

Omit both filters for the full set. By default the command fetches the latest Overture release
and caches each city's extract under `build/check/<release>/<city>/`. Pass a release name as a
positional argument to reuse an older extract. A timed case also downloads time zone data for
the temporary tile build.

The command writes `build/check/expected.md` and exits with a nonzero status if a trip on the
Overture build has an unexpected failure. With `--osm` it also routes on tiles built by Valhalla
from `build/osm/<city>.osm.pbf`, when present. See [how to prepare an OSM extract](../checks/osm.py).
The OSM column gives a second opinion. Only the Overture results affect the case verdict.

## Compare the source and the tiles

The monthly job runs the cases on the candidate release after the 2,000-trip
comparison, even if that comparison raised a trip alarm. Repeat it locally with

```bash
uv run python checks/expected.py 2026-12-16.0 --evidence
```

The extra check scans the finished tiles once, then discards them. In
`build/check/expected.md`, look for a known failure that now passes or a case
whose source ID no longer exists. The latter needs review. The table counts
actual node records across road hierarchy levels. Copies of a junction can
appear on several levels. The broad trip comparison has no departure times.
The cases enable time zones in cities with timed trips, including London.

In `build/check/expected.json`, look up `areas.<city>.segments.<id>` for each
case and its turn target. A missing segment has a null entry. The ordered
`access_restrictions` come from the release extract and `inferences` from the
converter. Compare these with the route result before retiring a workaround.
The JSON includes tile coverage and a database hash when time zones were enabled.
See the [Boston controls](routing-evidence.md#when-to-remove-an-interpretation)
and [time zone instructions](runbook.md#time-zones).

## Contribute a case

1. Choose a city in [regions.toml](../checks/regions.toml) and a short, unambiguous route.
   Leave room on both sides of a restriction for a detour. Starting a truck directly on a
   restricted section can move the start onto a nearby street.
2. Find the relevant segment in the cached `segments.parquet`. Inspect the road's geometry,
   connector IDs, access rules and prohibited transitions. Note the release you used.
3. Add a `[[case]]` to [expected.toml](../checks/expected.toml). Give it a unique name and
   explain the rule in a comment. Include a control that changes one condition, such as the
   travel direction, vehicle weight or departure time.
4. Run the cases for that city. Include the release name and the resulting rows with your change.
   Check the geometry if the result differs from your prediction.

For example, the Nairobi approach runs backward along the first segment to its start, then
backward along the second from its end. The two pieces meet at the same connector.

```toml
[[case]]
name = "Cars avoid the prohibited turn from Ralph Bunche Road into Valley Road"
city = "nairobi"
mode = "auto"
segment = "aba398f0-a6da-4b0e-ba74-4ecc3b531c93"
along = [0.55, 0.0]
turn = { segment = "454cd3af-7cb7-46bf-9e9a-09f5270aa415", along = [1.0, 0.87] }
expect = "avoid"
```

- `along` gives the starting and ending fractions of the line in travel order. Each fraction
  is between 0 and 1. Omit `turn` for a trip along a single segment. For turns, use segments
  that share an endpoint and its connector ID. The engine receives just the start and end
  of the trip, leaving it free to choose another way.
- `options = { weight = 20.0 }` passes a weight in tonnes to Valhalla's truck costing.
  `height` is in meters. Use the same vehicle in the control apart from the property under test.
- `depart = "2026-12-14T23:00"` gives a local departure at the starting point, down to the
  minute. Keep the quotes. Choose times far enough from the boundary that you know which
  rule should apply when the vehicle reaches the restricted section.

## Read a result

For `use`, the route and the requested line must each fit within a five-meter buffer of the
other. The route can be up to 10% longer plus 20 m. For `avoid`, each line must leave the
other's buffer and the route must exceed that length threshold. A loop that still covers
the entire requested line is inconclusive. Parallel roads within the tolerance can be hard
to distinguish.

Both outcomes require arrival within five meters of the requested endpoint and a start within
five meters of the requested origin. A distant snap, a missing or disconnected segment, no route
or inconclusive geometry calls for review. Use `issue` to record context. Only an explicit
`known_failure` of `use`, `avoid` or `off_target` with an issue can excuse that exact outcome.
