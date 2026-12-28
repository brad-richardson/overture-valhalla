# Schema coverage

Every field and value of the Overture `segment` type, and the `infrastructure` points that affect
routes, and what each becomes in Valhalla tiles.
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
| `names.primary`, `common` rules | name | Including `between`, and `side` as left and right names. A name with semicolons is several names, as in OSM. |
| `names` `official` rules | official name | |
| `names` `alternate`, `short` rules | alternate name | Only if `alternate_names = true`. Valhalla ignores them by default too. |
| `routes` `network`, `ref` | route number | `US:I` + `95` becomes `I 95`, the form Valhalla's instructions expect. County routes in the US get `CR` (`CTH` in Wisconsin, `PR` in Louisiana): `US:MN:Itasca:CSAH` + `7` becomes `CR 7`. The number stays bare for townships, in Michigan, and for lettered roads in Illinois and South Carolina. State roads get the letters OSM uses there: `FM 1378`, `SR 4` in Ohio, `N-2` in Nebraska, otherwise the state's (`MA 2A`). Several numbers on a US road go interstate, US, state, county, historic, each by number, as OSM's `ref` mostly has them; elsewhere they stay in the order they come. `MX:MX` gets `MEX`, a Mexican state its letters, and British Columbia, New Brunswick and Manitoba theirs. |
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
| … `is_abandoned` | nothing | The road stays open unless an access rule or another flag closes it, as in Valhalla's OSM build. |
| `level_rules` | layer | Requests can ask for one with `preferred_layer`. |

### Infrastructure points

Points from the `base` theme, with `type = "infrastructure"` in the config. Overture does not say which
road a point belongs to, so we use those on exactly the same spot as a road vertex.

| `class` | Valhalla | Notes |
|---|---|---|
| `traffic_signals`, `stop`, `give_way` | signal, stop, yield | Which way it faces comes from `source_tags`. |
| `gate`, `lift_gate`, `swing_gate` | gate | Open to all unless `source_tags` say otherwise. So is a `bollard` with `bollard=rising`. |
| `bollard`, `block`, `chain`, `cycle_barrier`, `kissing_gate` | bollard | Closed to motor vehicles unless `source_tags` say otherwise. |
| `jersey_barrier` | closed to all | |
| `barrier` | gate, bollard or closed to all | By `barrier` in `source_tags`, as Valhalla does: `yes` is a gate, `fence` closes the way. Others are ignored. |
| `toll_booth`, `border_control` | same | |
| `motorway_junction` | exit number and name | From `ref`, `ref:left` and `ref:right` in `source_tags`. Left and right come from the shape of the roads. |

### Divisions

Countries and states from the `divisions` theme, with `type = "division_area"` and `type = "division"`
in the config. They become Valhalla's admin database.

| Overture | Valhalla | Notes |
|---|---|---|
| `division_area` with `subtype` `country` or `dependency` | admin level 2, `iso_code` from `country` | Where a division has a shape that takes in its waters (`is_territorial`), that one is used, as OSM's boundaries do. |
| `division_area` with `subtype` `region` | admin level 4, `iso_code` from `region` after the `-` | Its parent is the country with the same `country`. |
| `names` `primary`, and `common` `en` | `name`, `name_en` | |
| `division` `norms` `driving_side` | `drive_on_right` | A state without one takes its country's. |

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
| `names` translations | They need an admin database that says which languages to use where. Ours, from Overture's divisions, has no default language for a country. Without one, every translation would be read out. |
| `access_restrictions` combining vehicle conditions, or a minimum size | Supported upper bounds in a denial without time or purpose conditions are interpreted as independent limits. See `separate_vehicle_limits` below. |
| `access_restrictions` `denied` only for some purposes or people | |
| A closed road that `during` opens at certain times | Valhalla ignores time rules if a request has no time, so the road would always be open. We keep it closed. |
| `during` with `sunrise` or `sunset` | The tile build prints how many. |
| `sources`, `version`, `bbox`, `theme`, `type` | Not about routing. |

See [consumer interpretations](input.md#consumer-interpretations) for the access
rules and inferred attributes reported in `inferences.parquet`. Detection of roundabouts
from geometry requires `infer_roundabouts = true`.

The transform records skipped segments and rules in `skipped.parquet`. The native writer runs
later and reports unrecognized times in its log and tile manifest. See [routing evidence](routing-evidence.md)
for examples and the distinction between the two stages.

## Used by Valhalla, missing from Overture

| | Effect seen in the [comparison](findings.md#compared-with-osm) |
|---|---|
| Bike lanes and tracks on roads, and cycle route networks | Bikes avoid main roads that have lanes |
| Cycling both ways on a one-way street | Detours. See [findings](findings.md#overture-data). |
| Who a ferry carries, and how long it takes | Cars cannot use any ferry by default |
| Lanes and turn lanes, roundabouts, toll roads | No lane guidance, "take the second exit" or toll avoidance |
