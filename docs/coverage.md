# Schema coverage

Every field and value of the Overture `segment` type, and what it becomes in Valhalla 3.9.3 tiles.
Rules that cover part of a segment (`between`) cut it there, so each part gets its own value.

## Used

| Overture | Valhalla | Notes |
|---|---|---|
| `id` | way id | Numbered. `way_map.parquet` maps back to the segment id and the part of it. |
| `geometry` | edge shape | |
| `connectors` | nodes | Shared connector ids are the only thing that joins segments. |
| `subtype` `road`, `water` | road, ferry | Ferries carry foot and bikes only, unless `cars_on_ferries = true`. |
| `class` | road class, use, and default speed, surface and access | Defaults are those of Valhalla's `lua/graph.lua`. |
| `subclass`, `subclass_rules` | use, link | `link`, `sidewalk`, `crosswalk`, `parking_aisle`, `driveway`, `alley`, `cycle_crossing` |
| `names.primary`, `common` rules | name | Including `between`, and `side` as left and right names. |
| `names` `official` rules | official name | |
| `names` `alternate`, `short` rules | alternate name | Only if `alternate_names = true`. Valhalla ignores them by default too. |
| `routes` `network`, `ref` | route number | `US:I` + `95` becomes `I 95`, the form Valhalla's instructions expect. |
| `destinations` `labels` | signs on the way turned into | By label type. On two-way roads all text goes in the per-direction field. |
| `access_restrictions` `access_type`, `heading`, `mode` | access per direction for 10 modes | |
| … `using`, `recognized` | destination only (cars and trucks separately) | `to_farm` and `for_forestry` close the road, as in Valhalla. |
| … `designated` + `hgv` | truck route | |
| … `vehicle` | height, width, length, weight and axle limits | With `using`: "except to reach a destination here". |
| … `during` | timed closure, timed destination only | Applied when a request has a `date_time`. |
| `speed_limits` `max_speed` | speed and posted limit per direction | |
| … `mode` `hgv` or `truck` | truck speed | |
| … `during` | conditional speed limit | |
| `prohibited_transitions` | turn restrictions | Through up to 31 ways, by mode, by time. |
| `road_surface` | surface | |
| `road_flags` `is_bridge`, `is_tunnel`, `is_link`, `is_indoor` | same | |
| … `is_under_construction` | construction | Closed unless a request sets `ignore_construction`. |
| … `is_abandoned` | left out | |
| `level_rules` | layer | Requests can ask for one with `preferred_layer`. |

## No equivalent in Valhalla

| Overture | |
|---|---|
| `subtype` `rail` | Valhalla routes public transport from timetables (GTFS), not tracks. |
| `destinations` `symbols` | Signs hold only text. |
| `destinations` `from_connector_id`, `heading` | A sign belongs to the road turned into, whichever way you come. |
| `speed_limits` `min_speed`, `is_max_speed_variable` | |
| `speed_limits` for one mode other than car or truck | |
| `width_rules` | Valhalla knows width limits for vehicles, not how wide a road is. |
| `road_flags` `is_covered` | |
| `routes` `name`, `symbol`, `wikidata` | Only the number is used in instructions. |
| `names` translations | They need an admin database that says which languages to use where. Without it, every translation would be read out. |
| `access_restrictions` with two `vehicle` conditions at once, or a minimum size | |
| `access_restrictions` `denied` only for some purposes or people | |
| A closed road that `during` opens at certain times | Valhalla ignores time rules if a request has no time, so the road would always be open. We keep it closed. |
| `during` with `sunrise` or `sunset` | The tile build prints how many. |
| `sources`, `version`, `bbox`, `theme`, `type` | Not about routing. |

Wherever one of these could change a route, the segment is listed in `skipped.parquet` with the reason.

## Used by Valhalla, missing from Overture

| | Effect seen in the [comparison](findings.md#compared-with-osm) |
|---|---|
| Bike lanes and tracks on roads, and cycle route networks | Bikes avoid main roads that have lanes |
| Cycling both ways on a one-way street | Detours. See [findings](findings.md#overture-data). |
| Who a ferry carries, and how long it takes | Cars cannot use any ferry by default |
| Traffic signals, stop and give-way signs | About half of the 3% difference in Boston trip times, in an earlier experiment |
| Lanes and turn lanes, roundabouts, tolls, gates and bollards, exit numbers | No lane guidance, "take the second exit" or toll avoidance |
