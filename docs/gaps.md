# Gaps: what Overture data cannot tell a router

This lists what routes lose when they're built from Overture data instead of OSM, ranked by how much
it changes routes. For each gap it says where the information is lost, how much is lost, what this
build does about it, and what would fix it. Please keep it up to date: anyone building from Overture
data runs into the same gaps.

The [routing evidence index](routing-evidence.md) connects examples from both Overture and
Valhalla to controls and follow-up checks.

## How we measured

We build the same area twice: once from an Overture release with this build, and once with
Valhalla's own build from OSM. Then we compare the two in two ways:

- **Routes** (`checks/osm.py`). We ran 400 trips per area: 200 by car, 60 by truck, 70 walking and
  70 by bike. In the cities, car trips are up to 15 km in a straight line. Across Massachusetts they
  are up to 200 km.
- **Edges** (`checks/edges.py`). For each road, we compare access, one-way, turn bans, signs, node
  types and every attribute both builds store. We also find the parts of the car network that can't
  be reached from the main one. We did this for Massachusetts, for Zurich and London, and for two large
  areas: the lower 48 states and Germany.

Unless an entry says otherwise:

- figures are for release 2026-11-18.0 (OSM data up to 2026-10-31), against OSM of 2026-11-30;
- "Massachusetts" is the Massachusetts build, which takes in the edges of its neighbours, so some
  examples are in Connecticut, Rhode Island, New York or New Hampshire;
- "km" is length of road, counting each road once;
- the examples are GERS ids of Overture segments, with the OSM way the segment came from.

Sizes for Massachusetts, Boston, Zurich, London and the lower 48 states are all from builds made on
2026-12-22 with the same code, and so are the trips in the table below. "Lower 48" is a box that takes
in southern Canada and northern Mexico.

"Germany" is the country with 30 km around it, built the same day. 2,818,000 of the 3,139,000 km in OSM's build
have a matching edge here. Most of the rest are roads that the two builds cut in different places, and that
hits motorways hardest, so sizes on motorways are too low.

"World" sizes come from a count, not from a build. We matched every road way of OSM (2026-11-30) to the
release by way id and version, which covers 98.6% of the release's 91.8 million km. Then we looked for tags that
carry a rule but left no value in Overture. Gaps 49 to 60 and the size of gap 15 come from that count. **Their
effect on routes isn't measured**, because that needs both builds of the area.

`checks/expected.toml` has a known-answer trip for several gaps.

Trips with no flag in the [original time and distance comparison](what-works.md#comparing-trips).
Each build used its own boundaries for countries and driving side.

| | Car | Truck | Walking | Bike | All |
|---|---|---|---|---|---|
| Boston | 194 | 56 | 69 | 59 | 378 |
| London | 188 | 55 | 70 | 60 | 373 |
| Zurich | 185 | 54 | 67 | 54 | 360 |
| São Paulo | 194 | 57 | 69 | 63 | 383 |
| Nairobi | 186 | 52 | 70 | 68 | 376 |
| Massachusetts | 194 | 57 | 68 | 67 | 386 |

Bikes differ most in most areas, because of the bike lanes, contraflow and `bicycle=dismount` below. In
London, every way our build closed to bikes on a route OSM's build took is tagged
`bicycle=dismount`.

**Germany, long trips.** 300 trips: 100 by car, 75 by truck, 75 by bike and 50 on foot, three quarters of them
between towns and the rest within cities. Seven truck trips have no route in either build. Of the other 293, 135
differ by over 5%, in time or in how much of the route is shared:

| | Trips | Differ | Main cause |
|---|---|---|---|
| Car and truck | 168 | 71 | Construction flag 35 (gap 3); a rule for heavy trucks read as a rule for all 7 (gap 43); farm-only roads 7 (gap 42); track speeds where a trip starts or ends 7 (gap 19); a rule for the middle lane 3 (gap 40); a weight limit lost 1 (gap 39); a turn ban on the wrong movement 1; newer OSM edits 2; the two routes cost nearly the same 7; not known 1 |
| Bike | 75 | 58 | Surface 27 (gap 23) and 2 from other surface values; painted bike lanes 8 (gap 20); farm-only roads 6 (gap 42); bike routes 3 (gap 22); track grade 3 (gap 19); contraflow 3 (gap 11); bicycle streets 2; construction flag 1; not known 3 |
| Walking | 50 | 6 | Not traced |

To find these causes we drove both routes on both builds and compared the cost of every stretch. The first version of
this table gave the construction flag 24 trips and left 25 open. It relied on a rerun with construction
ignored, and on long trips that rerun misses motorways that are open again.

### Where a gap is lost

We give one of these for each gap, and keep them apart:

- **Source**: the source data doesn't have it, or has it wrong.
- **Schema**: the Overture schema has nowhere to put it.
- **Pipeline, bug**: the schema could hold it, but Overture's conversion from OSM loses or changes it.
- **Pipeline, choice**: the schema could hold it, and someone has to decide what the data should say first.
- **This build**: Overture has it, and we don't use it yet.

| Lost in | Gaps |
|---|---|
| Pipeline, bug | 24, and part of gap 16 |
| Pipeline, choice | 7 (9, 10, 22, 23, 47, 50, 52), and part of gap 16 |
| Schema | 26 |
| Source | 1 (17) |
| Not known | 1 (38) |

**Comparing against OSM can't show OSM's own mistakes.** They are in both builds, so nothing differs. One gap in
the source means one we noticed, not that OSM has only one.

We checked every Schema gap against the schema's main branch of 2026-12-17: see
[what the schema has](#what-the-schema-has).

**Confidence**:

- *High*: measured, with the cause checked on examples.
- *Medium*: measured, with the cause inferred.
- *Low*: seen in examples only, or not measured.

## Ranked list

Ranking rules:

- Roads closed that should be open, or open that should be closed, come first. So do turns banned
  or allowed wrongly. These give routes that are impossible or illegal.
- Next come gaps that change which route is cheapest.
- Last come gaps that change only what the instructions say.

Gaps 39 to 60 were found last and keep their numbers, so that links to the others still work. Within each
group, larger and more certain gaps rank higher. Some gaps this build works around rank
high anyway: anyone reading the data as the schema says still gets them.

| # | Gap | Lost in | Massachusetts | Confidence |
|---|---|---|---|---|
| 1 | [Car ferries closed to cars](#1-car-ferries-are-closed-to-cars) | Pipeline, bug | 2,137 km of island roads cut off | High |
| 2 | [Access rules in the wrong order](#2-access-rules-come-out-in-the-wrong-order) | Pipeline, bug | 11,284 segments | High |
| 3 | [Open roads marked under construction](#3-open-roads-are-marked-under-construction) | Pipeline, bug | 65 ways; 19.9 km cut off | High |
| 42 | [Farm-only roads open to all](#42-farm-only-roads-are-open-to-everyone) | Pipeline, bug | Germany: 70,000 km | High |
| 39 | [Weight limits by axles wipe all access rules](#39-a-weight-limit-by-axles-wipes-all-access-rules) | Pipeline, bug | 1.5 km of one-way road; lower 48 about 260 km | High |
| 43 | [A rule for one kind of vehicle applies to all](#43-a-rule-for-one-kind-of-vehicle-applies-to-everyone) | Pipeline, bug | Germany: 967 km; world: 1,809 km | High |
| 11 | [Contraflow for bikes dropped](#11-contraflow-for-bikes-is-dropped) | Pipeline, bug | 37.7 km; Germany 5,267 km | High |
| 4 | [Timed turn bans dropped](#4-timed-turn-bans-are-dropped) | Pipeline, bug | 548 turns | High |
| 5 | [U-turns that "only" bans forbid](#5-u-turns-that-only-bans-forbid-are-allowed) | Pipeline, bug | 476 turns | High |
| 6 | [Turn bans through another road](#6-turn-bans-through-another-road-hit-the-wrong-traffic) | Pipeline, bug | 9 legal turns banned; London 81 | High |
| 49 | [The one allowed turn banned](#49-the-one-turn-a-sign-allows-gets-banned) | Pipeline, bug | World: 9,580 turns | High |
| 40 | [A closed middle lane closes the road](#40-a-closed-middle-lane-closes-the-road) | Pipeline, bug | Lower 48: 44 km closed to cars | High |
| 44 | [Closures with a day or a holiday dropped](#44-closures-with-a-day-or-a-public-holiday-are-dropped) | Pipeline, bug | Alps: 264 km; Germany: 118 of 164 km with holidays | High |
| 59 | [Military and official roads open](#59-military-and-official-roads-look-open) | Pipeline, bug | World: 6,048 km | High |
| 51 | [Winter roads open all year](#51-winter-roads-are-open-all-year) | Schema | World: 73,489 km | High |
| 53 | [Closed or slower by weather](#53-closures-and-speeds-that-depend-on-the-weather-are-dropped) | Schema | World: 4,509 km closed when wet | High |
| 54 | [Four-wheel drive only](#54-roads-for-four-wheel-drive-only-look-like-any-other) | Schema | World: 102,062 km | High |
| 55 | [Mopeds, trailers and others](#55-mopeds-trailers-and-other-vehicles-have-no-rules) | Schema | World: mopeds 40,996 km | High |
| 7 | [Emergency access roads open to cars](#7-emergency-access-roads-are-open-to-cars) | Pipeline, bug | 66.3 km | High |
| 8 | [HOV lanes open to all cars](#8-hov-lanes-are-open-to-all-cars) | Schema | 45.5 km | High |
| 9 | [Implied one-way dropped](#9-one-way-that-osm-only-implies-is-dropped) | Pipeline, choice | 371 roundabout ways, 15.3 km | High |
| 10 | [One-way for people on foot](#10-one-way-applies-to-people-on-foot) | Pipeline, choice | Nearly every one-way street | High |
| 52 | [Motor roads open to bikes](#52-motor-roads-look-open-to-bikes-and-walkers) | Pipeline, choice | World: 61,377 km | Medium |
| 12 | [Private roads read as open](#12-private-roads-read-as-open-to-all) | Pipeline, bug | 188,158 segments | High |
| 13 | [Turn bans for some vehicles lost](#13-turn-bans-for-some-vehicles-are-lost) | Pipeline, bug | 20 + 119 relations | High |
| 14 | [Hazardous loads and axle load](#14-hazardous-loads-and-axle-load) | Schema | 139 km closed to hazmat | High |
| 15 | [Size limits merged](#15-separate-size-limits-are-merged-into-one-rule) | Pipeline, bug | 56 segments; world: 42,486 | High |
| 46 | [Weight limits without their exceptions](#46-weight-limits-lose-their-exceptions) | Pipeline, bug | Germany: 1,700 km | High |
| 58 | [Permitted weight not read](#58-weight-limits-by-permitted-weight-arent-read) | Pipeline, bug | World: 9,720 km | High |
| 57 | [Conditions without a unit](#57-conditions-on-weight-or-size-without-a-unit-are-dropped) | Pipeline, bug | World: 20,368 km | High |
| 45 | [Times run together](#45-times-are-run-together) | Pipeline, bug | World: 42,616 segments | High |
| 16 | [Open roads marked abandoned](#16-open-roads-are-marked-abandoned) | Pipeline, bug and choice | 186 ways that cars can use; London 58 | High |
| 17 | [US weights without a unit](#17-us-weights-without-a-unit) | Source | 110 km | Medium |
| 18 | [Tolls](#18-tolls) | Schema | 361 km of road | High |
| 19 | [Track grade](#19-how-rough-a-track-is) | Schema | Not measured here | High |
| 41 | [Advisory speeds](#41-advisory-speeds-on-ramps) | Schema | Lower 48: 9,236 km | High |
| 48 | [No speed limit, and walking pace](#48-no-speed-limit-and-walking-pace) | Schema | Germany: 6,700 km without a limit | High |
| 50 | [Speed limits written as a name](#50-speed-limits-written-as-a-name-are-dropped) | Pipeline, choice | World: 135,529 km | High |
| 23 | [Bare ground and compacted gravel read as gravel](#23-bare-ground-becomes-unpaved) | Pipeline, choice; schema for `compacted` | 6,293 km; Germany 11,000 km of `compacted` | High |
| 56 | [Surfaces that become "unknown"](#56-surfaces-the-conversion-doesnt-know-become-unknown) | Pipeline, bug | World: 96,127 km | High |
| 20 | [Painted bike lanes](#20-painted-bike-lanes) | Schema | 2,266 km | High |
| 60 | [Bicycle streets](#60-bicycle-streets-look-like-ordinary-streets) | Schema | World: 9,425 km | High |
| 47 | [Cycleways a sign makes compulsory](#47-cycleways-a-sign-makes-compulsory) | Pipeline, choice | Germany: 22,463 km | High |
| 21 | [Walk your bike](#21-walk-your-bike) | Schema | 49 km | High |
| 22 | [Bike route networks](#22-bike-route-networks) | Pipeline, choice | 2,342 km | High |
| 24 | [Hiking difficulty](#24-hiking-difficulty) | Schema | 1,011 km | High |
| 25 | [Roundabouts](#25-roundabouts) | Schema | 24.6 km after inference | High |
| 26 | [Lane counts](#26-lane-counts) | Schema | 7,101 km | High |
| 27 | [Shared paths](#27-whether-a-path-is-shared) | Schema | 962 km | High |
| 28 | [Shoulders](#28-shoulders) | Schema | 86 km | Medium |
| 29 | [Drive-throughs](#29-drive-throughs) | Schema | 211 km | High |
| 30 | [Ferry crossing times](#30-ferry-crossing-times) | Schema | 59 of 83 ferries | High |
| 31 | [Signals, stops and gates](#31-signals-stops-and-gates-are-not-linked-to-roads) | Schema | 2.7% of signals | High |
| 32 | [Sidewalks and lighting](#32-sidewalks-and-street-lighting) | Schema | 817 km; 3,116 km | High |
| 33 | [Elevators and parking](#33-elevators-and-parking) | Schema (elevators) | 98 elevators | Low |
| 34 | [Turn lanes](#34-turn-lanes) | Schema | 18,976 roads | High |
| 35 | [Direction of a numbered route](#35-which-way-a-numbered-route-runs) | Schema | 1,922 km | High |
| 36 | [Exit numbers](#36-exit-numbers) | Schema | 321 exits; 60 differ | High |
| 37 | [A road's own number](#37-a-roads-own-number) | Pipeline, bug | Not split out here | High |
| 38 | [Guide signs](#38-guide-signs) | Not checked | 251 + 112 missing | Low |

## Impossible or illegal routes

### 1. Car ferries are closed to cars

**Wrong:** No ferry in the Massachusetts data has an access rule, so nothing says which ferries take
cars.

**Lost in:** Pipeline, bug: it only converts access tags for roads. OSM has it, as `motor_vehicle`,
`motorcar` and `hgv` on the ferry route. The schema has room for it, since water segments take
`access_restrictions`.

**This build:** Closes every ferry to cars and trucks: a passenger ferry open to cars would be
worse.
`cars_on_ferries = true` opens them all.

**Size:**

- Massachusetts: five islands with 2,137 km of road can't be reached by car:
  - Martha's Vineyard, 1,246 km;
  - Nantucket, 684 km;
  - Fishers Island, 78 km;
  - Chappaquiddick, 77 km;
  - Prudence Island, 52 km.
- Massachusetts: 11 of the 81 ferries, 144 km, are tagged in OSM as taking cars. 55 are tagged as not
  taking them, and 15 have no tag. OSM's build opens those too, so it opens 202 km to cars that is
  closed here, and 521 km to trucks.
- Lower 48: none of the 1,038 ferries has an access rule. In OSM, 249 are tagged as taking cars, about
  5,980 km, 537 as not, and 249 have no tag. On matched routes, OSM's build opens 11,100 km to
  cars that is closed here.
- Lower 48: 108 parts of the network, with 30,800 km of road, are cut off here and joined by a car
  ferry in OSM's build.
- Lower 48 trips: 5 of 728 found a route only on OSM's tiles, four by ferry and one through
  Mexico.

**Zurich and London:** Neither city's OSM build opens a ferry to cars, so this can't be checked
there.

**Examples:**

- `f570034c-ae8f-4031-a12c-e946d221deff` (w71493738), from Woods Hole;
- `805917b2-f1fd-47ed-b21c-31d9af859504` (w19385076), to Block Island;
- `a66187d7-db8a-4f9d-a767-343a5a21e54f` (w45127361), from New London.

**Routing:** There is no car or truck route to the islands. Elsewhere, cars take a long detour
around a car ferry.

**Fix:** Pipeline. Convert the ferry route's vehicle tags into access rules, as for roads. The schema
should also say what a ferry with no rule means.

**Issues:** None. OvertureMaps/data#273, which asks where ferry routes are, is related.

**Confidence:** High.

### 2. Access rules come out in the wrong order

**Wrong:** Rules come out in an order that "last matching rule wins" reads wrongly. For example,
`oneway=yes` with `hgv=destination` becomes `denied: backward` followed by `allowed: hgv
at_destination`.

**Lost in:** Pipeline, bug.

**This build:** A rule with a heading or a size limit outranks a general `allowed`. See
[findings](findings.md#overture-data).

**Size:** Massachusetts:

- 11,284 segments are open to trucks against one-way traffic;
- 753 are open to cars against one-way traffic;
- 296 are open to trucks over a size limit.

**Germany:** 1,844 km of road that bikes may use is closed to them here, mostly forest tracks with
`vehicle=forestry` and `bicycle=yes`: the bike rule comes first and the general one overrides it. Example:
`32ce9a2c-f31d-4505-9723-456d4a6725d8` (w41842486), 5.8 km.

**Examples:**

- `ff6f6a94-3efc-4391-ad39-de55551634df` (w8650557), Mount Vernon Street, Boston: `oneway=yes`
  with `hgv=destination`.
- `99b71e0d-b729-4777-b6ea-cecbe53d00ba` (w156494949): `denied: motor_vehicle` followed by
  `allowed: as_private`, so private trips by car pass where OSM bans all motor vehicles.

**Routing:** Read as the schema says, trucks and bikes can go the wrong way down one-way streets.
Trucks can also go under low bridges, and cars onto roads closed to them.

**Fix:** Pipeline. Sort the rules from general to specific before writing them, the way OSM's
access tags are read.

**Issues:** Reported. OvertureMaps/data#349 shows the same order problem: a delivery rule for trucks
reads as trucks-only.

**Confidence:** High.

### 3. Open roads are marked under construction

**Wrong:** `is_under_construction` is set on roads that are open. Examples are
`highway=secondary` with a leftover `construction=road`, and `construction=minor`, which in OSM
means works on a road that stays open. Valhalla's OSM build closes only `highway=construction`.

**Lost in:** Pipeline, bug: it reads a `construction` tag on an open road as the road being closed.
Some of the tags are import leftovers that should go in OSM too (source).

**This build:** Makes the road Valhalla's construction use, which is closed unless
`ignore_construction` is set.

**Size:** Massachusetts:

- 65 OSM ways that aren't `highway=construction` are under a flagged part of a segment, over 17.7 km
  (404 that are, and 11 edited since the release). Of the 65, 22 have `construction=footway`, 15
  `residential` and 15 `yes`;
- 56 parts of the network, with 19.9 km of road, are cut off here but connected in OSM's build;
- on matched roads, 12.7 km is closed to cars here.

**Zurich and London:** Zurich: 5 ways, 0.4 km, closed here and open in OSM's build. Examples are
Zwillikerstrasse, `87055fca-f21d-447d-9754-c1b8baab0f88` (w30709635: `highway=secondary`,
`construction=minor`), and Tulpenstrasse, `41c90a4b-d840-452f-a9f2-f67655399b0d` (w820432617,
`construction=minor`). Cut off here and joined in OSM's build for this reason: 4 parts, 0.8 km, in
Zurich; 2 parts, 0.7 km, in London.

**Lower 48:** 4,810 OSM ways, 1,430 km, are under construction here and open to cars in OSM's build. Some
opened after this release's data. Opening them would join 2,337 parts of the network, with 1,306 km of
road, that are cut off here and connected in OSM's build.

Few of these are motorways, but they do the most harm. Parts of I-40 at Hinton and Clinton, Oklahoma, and at Tijeras,
New Mexico, of I-44 and US 75 in Tulsa and of I-35 are open with works on them, `construction=minor` or
`widening`. Of 552 long car and truck trips across the lower 48, 28 take over 5% more or less time than on OSM's
build. When the request ignores construction, 12 do. Of the 155 that take another route for over 5% of the way,
the flag is the main cause in 106: it closes a piece of the route OSM's build takes.

**Germany:** 879 OSM ways, 112 km, not counting 342 that were edited since the release. The largest group is
`construction=minor`: 312 ways, 42 km, half of it motorway. Parts of the A 7 and A 4 near Kirchheim, the A 7 near
Göttingen and the A 45 near Siegen are closed here, and all are open. Example: the A 7 at Kirchheim,
`20f6dd1f-50d4-43e5-bb0e-6f2192316da2` (w1417259089). It is the main cause in 35 of the 71
long car and truck trips that differ. A detour costs up to 35 minutes.

**Examples:**

- Flanders Road, Westborough: `fcef83d5-f375-4c4e-aefc-f948d0b3ff28`,
  `6f0d8b69-e277-4b0c-bd34-dc28b12fe38b` and `b2c0ad38-7d8f-4711-ae45-0aeba2f11f7d` (w9417426:
  `highway=secondary`, `construction=road`, `condition=good`).
- Main Street (MA 122A), Grafton: `3a95fc68-cc18-4a98-9ec8-4b71e16873e1` (w8654732,
  `construction=road`).

**Routing:** The road is closed, so homes behind it can't be reached by car, and through routes
detour. We can't just ignore the flag. Of the 403 Massachusetts segments that really are closed, only 27
have an access rule that closes them to everyone.

**Fix:**

- Pipeline: set the flag from `highway=construction` only, not from a `construction` sub-tag on an
  open road. Deny access to everyone where it is set.
- Source: remove the leftover tags in OSM.

**Issues:** Reported, for `construction=minor` only.

**Confidence:** High.

### 4. Timed turn bans are dropped

**Wrong:** Turn restrictions that OSM has only as `restriction:conditional`, such as
`no_left_turn @ (Mo-Fr 07:00-09:00)`, are dropped.

An earlier version of this entry also counted relations that have a plain `restriction` too. Overture
bans those turns at all times, which is what the tags say, so that isn't a gap.

**Lost in:** Pipeline, bug.

**This build:** Follows the data.

**Size:** Massachusetts:

- 603 relations with a conditional restriction and no plain restriction. The tile comparison found
  548 turns open to cars here and banned at certain times in OSM's build. Of the 581 relations
  we could check in the release, 579 have no ban on the turn at all;
- Boston: we tried 46 of these turns on a weekday at 8:00 and at 22:00. In 34, OSM's build goes round at
  8:00 only, and ours always turns;
- the whole lower 48 has 228 timed turn restrictions.

Three of the 603 go through another road. [Checking the original relations](routing-evidence.md#timed-turns-through-an-intermediate-road)
confirmed the omissions in Overture. Valhalla 3.9.3 also lost their hours in the OSM build,
making those bans permanent. The 548 timed tile differences cannot capture that case.

**Zurich and London:** Zurich: 2 turns; London: 16. No ban at all for 3 of 4 relations in Zurich, 17 of 18
in London, and 90 of 93 in São Paulo.

**Examples:** Each is a turn from one segment to another at the point given.

- `85ec63d5-17c3-40d5-9ef6-5d6c5fb0b472` (w901057355) to `4a6cb3a4-8116-4059-b5a2-dca2db727c2d`
  (w665676755), at 42.22016, -71.11897.
- `7ef1db9a-2d0e-4960-99d6-8e096c969297` (w1247818289) to `d6b261b5-bb1e-46d8-9a01-7f21edeb63bb`
  (w9638318), at 42.39825, -71.18251: Concord Avenue into Old Concord Road, relation 7506254, banned Mo-Fr
  07:00-10:00. At 8:00 the trip is 1,059 m on OSM's tiles and 62 m on ours.
- `e7e7f930-d247-49c2-8827-5d91b87b9355` (w652490296) to `8045f367-f9ea-4f20-8de2-94091caa97bc`
  (w29988295), at 42.23007, -71.00263.

**Routing:** A turn banned at rush hour is allowed at all times.

**Fix:** Pipeline. Read `restriction:conditional` when there is no plain `restriction`.

**Issues:** Reported.

**Confidence:** High.

### 5. U-turns that "only" bans forbid are allowed

**Wrong:** `only_straight_on` bans every other turn, including the U-turn back onto the road you
came from. The conversion lists only the other roads.

**Lost in:** Pipeline, bug. The schema can say it: Massachusetts has 2,780 other U-turn rules.

**This build:** Nothing.

**Size:** Massachusetts: 476 U-turns are open to cars here and banned in OSM's build, nearly all
from `only_*` restrictions.

**Zurich and London:** Zurich: 136 U-turns; London: 287.

**Examples:**

- U-turn on `88a7093a-6027-4b9b-98ac-21767a660e41` (w49941268), at 42.21765, -70.92160;
- U-turn on `a0e96e2a-8c77-4d53-8bfe-2771c6fd63b5` (w1290569358), at 41.20716, -73.08815;
- U-turn on `0dcd0311-af7c-4f77-823c-ad242b29459d` (w364269217), at 41.20719, -73.08749.

**Routing:** Cars may U-turn where only one way on is allowed.

**Fix:** Pipeline. Add the U-turn onto the FROM road to the prohibited transitions, when that road
is two-way.

**Issues:** None.

**Confidence:** High.

### 6. Turn bans through another road hit the wrong traffic

**Wrong:** Some restrictions run through another road: their via is a way, not a node. "Only" ones
(`only_left_turn` and the like) say that traffic from road F must go through road V to road T. Overture
puts the bans for the end of V on V itself, so they apply to everyone on V, not just to traffic from F.
That bans legal turns.

**Lost in:** Pipeline, bug.

- **"Only" restrictions through a road:** `V → X` is written where it should be `F → V → X`.
- **`no_*` restrictions through a road** are nearly all there. A few start or end on the wrong piece of
  road, where several OSM ways become one segment or a segment ends partway along the `from` way. Then
  they ban a turn nobody can make.
- **Timed ones, and ones for some vehicles,** are dropped (gaps 4 and 13).

An earlier version of this entry said "only" restrictions of this kind are dropped. That was a mistake in
how we looked for them.

**This build:** Writes the prohibited transitions it is given. The data doesn't say which bans on V came
from an "only" restriction, so it can't narrow them.

**Size:** "Only" restrictions through a road whose ways are all in the release, and that weren't edited
since:

| | Massachusetts | London | Zurich |
|---|---|---|---|
| All | 17 | 131 | 2 |
| Bans for the end of V apply to everyone on V | 15 | 119 | 2 |
| Legal turns this bans here that OSM's build allows | 9 | 81 | 1 |
| Of those, turns that cars from another road can reach | 7 | 64 | 0 |

`no_*` restrictions through a road that Overture keeps: 799 of 807 in Massachusetts, 208 of 214 in London
and 71 of 71 in Zurich.

Turns that OSM's build bans this way and ours doesn't: 77 in Massachusetts, 137 in London and 2 in
Zurich. In London, 123 come from "only" restrictions. Of those, 83 are closed here anyway by the ban on
everyone, and 36 are U-turns on V, which Overture leaves out (gap 5). In Massachusetts:

| Cause | Turns |
|---|---|
| "Only" restriction, closed here anyway by the ban on everyone | 10 |
| "Only" restriction, open here | 4 |
| [Timed restriction absent in Overture and permanent on the OSM tiles](routing-evidence.md#timed-turns-through-an-intermediate-road) | 3 |
| `no_*` restriction dropped | 5 |
| The road between is closed in our build, so no car can make the turn | 15 |
| Edited since the release, way not in it, or no such restriction in OSM now | 7 |
| In Overture, but not on the same pieces of road | 33 |

We traced nine of the last group. In six the ban is on the wrong piece. In three our build bans the
same trip one step earlier or later, so nothing is lost.

**Examples:**

- Relation 5723926, London, is an `only_straight_on` for a cycleway (w676941773 through w384775330).
  Its bans are on `b471c025-f34f-4ff3-8c47-5e17f24b5015`, Newington Causeway, so no car may drive from
  there into Elephant and Castle. A trip of 85 m on OSM's tiles is 1,158 m on ours.
- Relation 15960039, Newton, Massachusetts: `only_right_turn` from Lewis Terrace (w116561860 through
  w1180345802). Its bans on `0a0613eb-6fea-4cd5-9c0b-2de07c094323` keep all of Washington Street's
  traffic out of Jackson Road: 42 m on OSM's tiles, 984 m on ours.
- Relation 2746409, London: `only_straight_on` through Holloway Road (w685540638). Its bans on
  `14bd2622-dd41-42fd-a999-8a4f5739cf10` keep traffic already on Holloway Road from carrying on along it.
  While this build left out the roads in gap 16, they turned a test trip of 11.9 km into 15.4 km, and
  without the two bans it was 11.9 km again. The trip now takes Highbury Place instead, which was still
  open to cars in OSM when the release was made, and is 11.0 km.
- Wrong side: relation 21463577 (w567273012 through w1562642638 to w567272186), near 42.40212,
  -71.04529. The ban is on `790a4cee-ec1f-4699-afda-0a2d534f7ed5`, which is one-way and leads away from
  the junction, not on the segment that ends there.
- Wrong connector: relation 20266795 (w1241112933 through w747903210 to w1427926766). The
  via's segment, `9cbe382f-c1c0-4689-8e02-1ca588d7aae7`, meets the first road twice, and the ban names
  the far end.

**Routing:** Cars detour round turns they may make. A few banned turns are allowed.

**Fix:** Pipeline. The schema can already say it: `sequence` takes more than one step.

- For "only" restrictions through a road, put the bans on F, with V as the first step.
- Take the connector where the OSM ways meet, not the end of the segment, and the piece that leads into
  it.

**Issues:** Reported.

**Confidence:** High for "only" restrictions; medium for the 33 on other pieces, as we traced only nine.

### 7. Emergency access roads are open to cars

**Wrong:** OSM's `service=emergency_access` marks a road for emergency vehicles only. It becomes an ordinary
service road. Some come out as `allowed: as_private` only.

**Lost in:** Pipeline, bug. The schema has the travel mode `emergency`, so `denied`, then `allowed` for
`emergency`, can be written today. An earlier version of this entry said there was no such mode. That was wrong.

**This build:** Treats them as ordinary service roads. It already reads those two rules as it should, so it needs
no change once they are there.

**Size:** Massachusetts:

- 902 edges, 66.3 km, open to cars here and kept for emergency vehicles in OSM's build;
- 58.3 km of that is on matched roads of the same length.

**Zurich and London:** Zurich: 5.1 km; London: 3.1 km.

**Examples:**

- `cfb46535-dd4d-4f36-b511-d056d61ed7db` (w19397613);
- `22ec9072-23c0-414b-acff-1410dbeac66b` (w17176437);
- `3fbe5dc9-7fd5-41a1-9097-97479fe7edb5` (w545324724).

**Routing:** Car routes cut through emergency links between dead ends and onto highways.

**Fix:**

- Pipeline: a `denied` rule, then an `allowed` one for `emergency`.
- Schema: its own docs suggest a status, `as_emergency_responder`, in place of the mode. Ask which one to use.

**Issues:** None.

**Confidence:** High for the size; medium on how each one comes out.

### 8. HOV lanes are open to all cars

**Wrong:** The minimum number of people per car, OSM's `hov:minimum`, is dropped. Only `hov=designated`
arrives, as `designated` for HOV.

That matters because `designated` alone doesn't ban anyone else: OSM's wiki says it "does not imply a
prohibition to other road users", and asks for a separate ban where there is one. These roads mostly
have none. Valhalla infers it. It treats a road as HOV only when it has `hov=designated` and an
`hov:minimum` of 2 or 3, no `hov:lanes` value other than `designated`, and isn't two-way, reversible,
alternating or conditional. Without the minimum, nobody can apply that rule to Overture data.

**Lost in:** Schema. HOV is a travel mode there, and nothing holds an occupancy.

**This build:** Follows the data, so the lone `designated` rule doesn't close the road to other cars.

**Size:** Massachusetts: 105 edges (94 OSM ways), 45.5 km, that OSM's build keeps for HOV, 10.6 km of
them ramps. All 105 have `hov:minimum=2`, and none has an explicit ban on other cars. The 31 segments
they became don't mention a minimum anywhere.

**Zurich and London:** Neither city has HOV lanes in OSM's build.

**Examples:**

- `751bd1b7-0c00-4fef-8e4d-c642a42dde9a` (w40603667), Hartford;
- `b738a8d5-4521-42e5-a724-2c1156b1c4b2` (w41099346);
- `7021bf4d-104d-46f0-8a51-7da2c2b2db88` (w95901047).

**Routing:** Car routes use HOV lanes and their ramps, and look faster than they are at rush hour.

**Fix:** Schema: a minimum occupancy on access rules, filled from `hov:minimum`. Then a router can apply
Valhalla's rule, or its own.

**Issues:** None.

**Confidence:** High.

### 9. One-way that OSM only implies is dropped

**Wrong:** `junction=roundabout`, `junction=circular` and `highway=motorway` are one-way in OSM
unless
tagged otherwise, but only an explicit `oneway` tag is converted.

**Lost in:** Pipeline, choice.

**This build:** Nothing yet. These roundabouts also aren't found by
[inference](#inferred-roundabouts), because the loop isn't one-way.

**Size:**

- Massachusetts: 371 roundabout ways, 15.3 km, that are one-way in OSM's build and two-way here. One
  motorway way, 0.1 km.
- Massachusetts, by segment: 761 of the 2,666 that are roundabouts in OSM, and 23 of 5,542 motorway
  segments, have a two-way part.
- Boston: 43 of 350 roundabout segments, and 1 of 316 motorway segments.
- Lower 48: 64,000 of the 143,000 segments that are roundabouts in OSM.

**Zurich and London:** Zurich: 158 roundabout ways, 6.6 km, such as
`4b0b5820-a7a1-4259-a7a3-16b70941e48f` (w508294270). London: 162 ways, 3.2 km, such as
`3a30c6a6-b2f3-4bc2-bdb4-121dfa6d0b6a` (w37678958).

**Examples:**

- `f8ff6528-26fa-4221-94c1-b82f38a0a0f1` (w592158059);
- `8eacc1b8-70cc-4723-8de1-941e35b1d116` (w8686580);
- `ab4d64ee-bb7d-48f2-817b-7d65ff4df0c4` (w1064118568).

**Routing:** Cars may go round a roundabout the wrong way.

**Fix:** Pipeline. Add `denied: backward` for these unless `oneway=no`.

**Issues:** OvertureMaps/schema#349.

**Confidence:** High.

### 10. One-way applies to people on foot

**Wrong:** `oneway=yes` becomes `denied: backward` with no mode.

**Lost in:** Pipeline, choice.

**This build:** Lets people on foot walk both ways, unless a rule names them. Like Valhalla, it does keep
them to one way on paths, footways and steps.

**Size:** Nearly every one-way street.

**Example:** `7290f470-180c-4573-ab93-4444acbad9b4` (w9184909), Taylor Street, Boston.

**Routing:** Read as the schema says, nobody may walk against the traffic.

**Fix:** Pipeline. Scope one-way rules to vehicles.

**Issues:** Reported.

**Confidence:** High.

### 11. Contraflow for bikes is dropped

**Wrong:** `oneway:bicycle=no` is dropped, so streets that are two-way for bikes are one-way for
them too.

**Lost in:** Pipeline, bug.

**This build:** Nothing: the data doesn't say.

**Size:** Massachusetts: 234 ways, 37.7 km, where OSM's build lets bikes ride against one-way
traffic
and ours doesn't. We haven't split these by tag (`oneway:bicycle=no`, `cycleway=opposite*`).

**Zurich and London:** Zurich: 752 ways, 70.5 km, such as `25810973-394b-4070-aeef-0f05cd36e5d2`
(w4389787). London: 1,723 ways, 90.1 km, such as `3c3229e0-1b92-4963-9c8d-397b163628aa` (w554369).

**Germany:** 5,267 km, all tagged `oneway:bicycle=no`, 4,304 km of it residential streets. Example:
Deichgrafenstraße, `8780e38e-bfb7-4a9d-9e39-209eca611cca` (w389858261), 826 m. The opposite is lost too:
482 km with `oneway:bicycle=yes` and no `oneway` are one-way for bikes in OSM's build and two-way here.

**Examples:**

- `6b46167a-1468-423b-b1d2-588368968d4c` (w142608863), Marshall Street, Boston;
- `bee39c75-1977-4e45-aef0-c4513b794556` (w8605323);
- `76c34404-0c70-4f5a-ae23-23bd0db8d8c0` (w8614740).

**Routing:** Bike routes lose contraflow lanes, often the quickest way through a neighbourhood.

**Fix:** Pipeline. Narrow the one-way rule to the other modes.

**Issues:** Reported.

**Confidence:** High. Only the Massachusetts size isn't split by tag.

### 12. Private roads read as open to all

**Wrong:** `access=private` becomes a single rule, `allowed` when `recognized: as_private`, with
nothing denying anyone else. Destination, customers, delivery and permit do the same.

**Lost in:** Pipeline, bug. The schema's own examples include the denial.

**This build:** Treats such a road as open only to trips that start or end on it, as Valhalla does
with OSM.

**Size:**

- Massachusetts: 188,158 segments have such a rule for `as_private` and no rule that denies everyone.
- Boston: 4,266 segments.

**Example:** `99b71e0d-b729-4777-b6ea-cecbe53d00ba` (w156494949) from gap 2 has this rule too.

**Routing:** Read as the schema says, a private road is a public one.

**Fix:** Pipeline. Write a `denied` rule before the exception.

**Issues:** Reported. OvertureMaps/data#349 is related.

**Confidence:** High.

### 13. Turn bans for some vehicles are lost

**Wrong:** `restriction:hgv`, `restriction:bus` and exceptions such as `except=bicycle` are lost.

**Lost in:** Pipeline, bug. The schema has `when.mode` for this.

**This build:** Nothing.

**Size:** Massachusetts:

- 20 relations for trucks or buses;
- 119 with an exception;
- no turn restriction in Overture's Massachusetts data names a mode.

**Examples:**

- r9049776, `restriction:hgv=no_right_turn`, from `5efb3597-f3d0-4447-aa8a-98452355bed7`
  (w591284856) to `5b672424-8454-4f29-96ee-a5989192cda4` (w591284855);
- r9138033, `restriction:hgv=only_right_turn`, from `82584b42-daf9-42b8-bc22-194a43762cd6`
  (w521565980);
- r1239903, `no_left_turn` with `except=bicycle`, from `ce1036c0-7dee-4479-a9b4-4187ebdf9faa`
  (w82473327).

**Routing:** Trucks and buses may make turns banned for them. Bikes may not make turns they are
exempt from.

**Fix:** Pipeline. Write `when.mode`: the vehicle for vehicle-only bans, and every other mode for
`except`.

**Issues:** None.

**Confidence:** High.

### 14. Hazardous loads and axle load

**Wrong:** OSM's `hazmat`, `hazmat:*` and `maxaxleload` have nowhere to go. The schema has no
hazmat mode, and it limits axle count, not axle load.

**Lost in:** Schema.

**This build:** Nothing.

**Size:** Massachusetts:

- OSM's build closes 139 km to hazardous loads, 116 km of it motorway, and ours none;
- OSM's build has 68 edges with an axle-load limit.

**Zurich and London:** London: 21 km where OSM's build has a hazardous-load rule and ours none.

**Examples:**

- `cdf92114-6ff2-4f31-8ca4-7d2b7aaf1402` (w31100777);
- `51514681-678a-41b7-a744-c1991ba04b9e` (w8648413);
- `a947b183-db58-4111-a0b9-aaae3f49dd96` (w8640548).

**Routing:** Truck routes with hazardous loads go through tunnels and over roads closed to them.

**Fix:** Schema. A hazardous-load condition on access rules, and axle load as a vehicle limit.

**Issues:** OvertureMaps/schema#553 (axle count only, closed).

**Confidence:** High.

### 15. Separate size limits are merged into one rule

**Wrong:** `maxheight=8'0"` with `maxlength=24'0"` becomes one `denied` that applies only when
height
is over 8 ft *and* length is over 24 ft.

**Lost in:** Pipeline, bug.

**This build:** Applies each condition as its own limit. With this, Valhalla's statistics count 179
edges with a length limit, against 106 before and 193 in OSM's build.

**Size:** World: 42,486 segments, 14,385 km. Venezuela has 25,593 of them, the US 2,356, France 2,198, Brazil 1,873
and Germany 1,807. Most pair height with weight. Massachusetts: 56 segments, nearly all on the Merritt Parkway,
and 6 rules pairing weight with height or length.

**Examples:**

- `f2c5aefb-875c-4586-9ce7-34a7a75e18dc` (w1060465238);
- `4aa80d88-a57c-4534-8d2f-b796800d970c` (w1053520869);
- `c1039904-0b5c-4782-bbdd-bfca61898f55` (w1101182172);
- `092dd067-d471-44e6-95db-213db2a299a3` (w391131411, Venezuela, 5 m and 20 t).

**Routing:** Read as the schema says, a vehicle that is only too tall, too long or too heavy may pass. Not measured on
routes, because this build works around it.

**Fix:** Pipeline. Write one rule per limit.

**Issues:** None.

**Confidence:** High.

### 16. Open roads are marked abandoned

**Wrong:** `is_abandoned` is set on roads whose `highway` tag in OSM is an open road. Going by the tags,
three kinds set it:

- any other `disused:` or `abandoned:` tag that says `yes`. A street with `disused:oneway=yes` was one-way
  once, and is marked as abandoned. This one looks like a mistake;
- `disused:highway` or `abandoned:highway`, with any value. That says the road used to be of another class.
  Castelnau in London, `disused:highway=primary`, is an open residential street now;
- `disused=yes` or `abandoned=yes`. Here the mapper does say that nobody uses the road.

**Lost in:** Pipeline: a bug for the first kind, a choice for the second. The third is what the mapper wrote.

**This build:** Ignores the flag, so the road is open unless an access rule or another flag closes it. The
flag was added for roads that are "no longer maintained", not closed ones, and Valhalla's OSM build keeps
these roads too. An earlier version left them out.

**Size:** OSM ways with an open `highway` tag that are marked, and how many of them cars can use in OSM's
build:

| | Massachusetts | For cars | London | For cars |
|---|---|---|---|---|
| Another tag with `yes` | 1 | 0 | 33 | 21, 0.9 km |
| `disused:highway` or `abandoned:highway` | 85 | 20, 7.8 km | 80 | 36, 2.0 km |
| `disused=yes` or `abandoned=yes` | 436 | 166, 58.1 km | 1 | 1, 0.1 km |

- Massachusetts: leaving out marked roads cuts off 18 parts of the network, 2.8 km, that are connected in
  OSM's build. None of them is down to the first kind.
- Three marked tracks, 1.3 km, are `smoothness=impassable`, and two marked service roads, 0.2 km, are for
  emergency vehicles only (gap 7). OSM's build closes all five to cars. Overture has neither tag, so they
  are open here.

**Zurich and London:** Zurich: 7 ways, none of them for cars. London: leaving them out cuts off 20 parts,
2.9 km. 12 of them, 1.3 km, are down to the first kind.

**Examples:** all in London:

- Goods Way, `c7ceb69f-df2e-451c-8add-c35c530afe46` (w17691742, `highway=tertiary`, `disused:oneway=yes`);
- Whitefriars Street, `5a1b9260-2ce1-4a2c-8fb6-7f302d6678dd` (w148677470, `highway=residential`,
  `disused:oneway=yes`);
- Castelnau, `136cc4cc-83a1-4399-962d-2e34f260bdc0` (w51892713, `highway=residential`,
  `disused:highway=primary`).

**Routing:** For anyone who leaves out marked roads, homes behind the hole can't be reached by car, and
through routes detour. From one end of Goods Way to the other is 0.4 km on OSM's tiles, and 3.8 km
without the marked roads.

**Fix:**

- Pipeline: don't set the flag from tags about something other than the road, such as `disused:oneway`.
- Schema: say what the flag means, and whether a road that only changed class should have it.

**Issues:** OvertureMaps/schema#132 added the flag.

**Confidence:** High. These tags predict the flag on 1,199 of the 1,206 ways in the three areas that have
any `disused` or `abandoned` tag.

### 17. US weights without a unit

**Wrong:** `maxweight=10` means 10 tonnes by OSM's rules, and the conversion makes it 10 t.
Valhalla's
own build reads every US weight as short tons, so the same tag is 9.07 t there.

**Lost in:** Source: which is right depends on the sign.

**This build:** Follows the data.

**Size:** Massachusetts: 110 km.

**Examples:**

- `0300d55f-8404-4396-83e0-c979819cf5e5` (w109587046);
- `feceec71-61b5-471f-82f4-e9b71e35be51` (w5637855);
- `9235e91c-6d28-4576-848d-bff263b4e8b4` (w5633577).

**Routing:** Our limits on those roads are 10% higher than in OSM's build.

**Fix:** Source: tag the unit in OSM.

**Issues:** None.

**Confidence:** Medium.

## Costlier or cheaper routes

### 18. Tolls

**Wrong:** OSM's `toll=yes` on roads has nowhere to go.

**Lost in:** Schema.

**This build:** Uses toll booths, which are points. Most tolls today are gantries with no booth.

**Size:**

- Massachusetts: 361 km of road with a toll in OSM's build and none here (283 km of main road, 78 km
  of ramps), plus 1,048 km of ferry routes.
- Boston: 1 of the 10 car and truck trips that differ. With tolls made free, OSM's build takes our route.

**Zurich and London:** Zurich: 88.8 km, 78.9 km of it main road; London: 3.7 km.

**Examples:**

- `8a6194e0-530b-4e4b-9b22-6205966b95cd` (w8617409);
- `04b80d85-350b-4504-af72-aa05c44319ad` (w8632565);
- `ecb1a716-9def-4239-86b4-b0b157a9c6e2` (w8632739).

**Routing:**

- Valhalla charges for entering a toll road. Without the flag, the Mass Pike looks free, and routes
  take it where OSM's routes don't.
- Routes can't avoid tolls when asked.

**Fix:** Schema. A toll flag on segments, and later costs.

**Issues:** None.

**Confidence:** High.

### 19. How rough a track is

**Wrong:** OSM's `tracktype` has nowhere to go.

**Lost in:** Schema.

**This build:** Drives every track at 15 km/h. Valhalla drives a track at 20 km/h for grade 1, down
to 10 km/h for grade 4, and 5 km/h without a grade.

**Size:**

- Zurich: 92% of its 12,800 tracks have a grade, most often grade 2 (15 km/h). At 5 km/h, 32 car
  trips took much longer detours than on OSM, some over twice as long. At 15 km/h, 23 more car trips
  matched in Zurich and 3 fewer in Nairobi, where most tracks have no grade.
- Massachusetts: 5 of the 6 car and truck trips that took less time on Overture start or end on a
  track with no grade, which OSM's build drives at 2 km/h once it is slowed for dirt.

**Example:** `8617e88c-e8a0-4528-b4c7-5e82b54ca751` (w570028572).

**Routing:** Car routes over tracks take the wrong time, and pick tracks over roads or roads over
tracks.

**Fix:** Schema. A track grade, or a general smoothness value.

**Issues:** None.

**Confidence:** High.

### 20. Painted bike lanes

**Wrong:** OSM's `cycleway=lane` and its variants have nowhere to go. A separate cycleway is a
segment
of its own, and is not affected.

**Lost in:** Schema.

**This build:** Nothing.

**Size:**

- Massachusetts: 2,266 km;
- Boston: up to 4 of the 11 bike trips that differ. The other 7 pass a street that is one-way for bikes
  only here (gap 11) or a path that is closed to them (gap 21).

**Zurich and London:** Zurich: 218 km; London: 511 km.

**Examples:**

- `a995f05c-bf74-4975-b982-149814964d4a` (w9115872);
- `fa9f46e6-c8d4-4546-9d1b-6650ddffa307` (w8768481);
- `73f5eb45-105f-4124-a6f7-ee4301b65520` (w8838815).

**Routing:** Valhalla strongly prefers roads with a bike lane. Without them, a road like
Commonwealth
Avenue looks like any busy road, and bike routes avoid it.

**Fix:** Schema. Bike lanes per side of a road.

**Issues:** None.

**Confidence:** High.

### 21. Walk your bike

**Wrong:** The conversion drops OSM's `bicycle=dismount`, so the path is left to the default for its
class, which for footways is no bikes.

**Lost in:** Schema: there is no way to say "walk".

**This build:** Nothing. Mapping it to `allowed` would let bikes ride at full speed where signs say
to walk.

**Size:**

- Massachusetts: 49 km;
- Boston: 723 ways;
- London: every way our build closed to bikes on a route OSM's build took.

**Zurich and London:** Zurich: 7 km; London: 105 km.

**Examples:**

- `841d1bf9-a718-4e83-8a4c-8677abe7d284` (w833915167);
- `1acbdad9-d7b0-4b6a-b361-f53ba612e036` (w544917174);
- `05d27933-94c5-46ae-bd66-9a92c8a65909` (w1000928724).

**Routing:** Valhalla lets bikes use such paths at walking speed. Without that, one test trip went
6.6 km around a 30 m path.

**Fix:** Schema. A "dismount" value for bikes.

**Issues:** None.

**Confidence:** High.

### 22. Bike route networks

**Wrong:** OSM's bicycle route relations are left out. Only road routes are converted.

**Lost in:** Pipeline, choice. `routes` has a free `network`, `name` and `ref`, so a bike route fits, with a network
such as `ncn`. A few road routes in the release already have `lcn` there. But `network` is described as a
"highway system" and nothing says what kind of route it is, so anyone who reads `routes` as road numbers would
show bike routes too. We had this under Schema before.

**This build:** Nothing.

**Size:**

- Massachusetts: 2,342 km;
- lower 48: 184,000 km.

**Zurich and London:** Zurich: 465 km; London: 1,561 km.

**Examples:**

- `1ce575c3-fe22-4d7f-be9c-65200d09b7c3` (w98825978);
- `aade7fe3-0f5b-4005-8e56-b63bb32dbcb7` (w341693386).

**Routing:** Valhalla's bike routes prefer roads on a signed bike network.

**Fix:** Pipeline, once it's decided how to tell bike routes from road routes. A field for the kind of route would be
clearest.

**Issues:** None.

**Confidence:** High.

### 23. Bare ground becomes "unpaved"

**Wrong:** OSM's `surface=ground` and `surface=compacted` both come out as `unpaved`, though one is bare
earth and the other a firm, rolled surface. An earlier version of this entry also named `dirt` and
`earth`. That was wrong: they come out as `dirt`.

**Lost in:** Pipeline, choice, for `ground`. `compacted` has no value in the schema that fits.

**This build:** Nothing: the data doesn't say.

**Size:**

- Massachusetts: 5,280 km of `ground` and 1,013 km of `compacted` read as gravel;
- lower 48: 226,000 km of `ground` and 108,000 km of `compacted`;
- Germany: 11,000 km of `compacted` that reads as a rougher surface than in OSM's build.

**Zurich and London:** Zurich: 1,137 km of `compacted` and 151 km of `ground`. London: 85 km and 116 km.

**Examples:**

- `4d907e51-0a5e-4ba8-b9d2-d9e37f743997` (w541148909);
- `b7ff1a45-6064-425b-b6a9-8c5daed0e78a` (w541001869);
- `10419e09-5c0d-435a-9f15-5e0620ec733f` (w825440375).

**Routing:** Valhalla reads `unpaved` as gravel, so to bikes bare ground looks smoother than it is, and a firm
compacted path looks rougher. In Germany this is the main cause in 27 of the 58 long bike trips that differ, most
of it from `compacted`: bikes leave good forest and field tracks.

**Fix:** Pipeline. Map `ground` to the schema's `dirt`. `compacted` needs a value of its own. `gravel` wouldn't
help bikes: it reads as the same rough surface.

**Issues:** None.

**Confidence:** High.

### 24. Hiking difficulty

**Wrong:** OSM's `sac_scale` has nowhere to go.

**Lost in:** Schema.

**This build:** Nothing.

**Size:** Massachusetts: 1,011 km.

**Zurich and London:** Zurich: 221 km, 42 km of it mountain hiking or harder, such as
`faf65f3b-d8ec-4efc-8a47-e809f6d53e31` (w27264176).

**Examples:**

- `9157ec51-eaa2-4d4d-86f9-2b999c129c3c` (w544947543);
- `eb530a3c-0038-4732-a980-63db2e613c96` (w297115129).

**Routing:** Valhalla's walking routes keep off trails harder than the hiker asks for, which by
default is anything beyond a hiking trail. Without the grade, walking routes can take alpine routes.

**Fix:** Schema. A trail difficulty.

**Issues:** None.

**Confidence:** High.

### 25. Roundabouts

**Wrong:** OSM's `junction=roundabout` has nowhere to go.

**Lost in:** Schema.

**This build:** Optionally detects roundabouts from geometry. The figures below used
[inference](#inferred-roundabouts).

**Size:** Massachusetts: 24.6 km of OSM's roundabouts aren't found by inference. For how much inference finds, see
[below](#inferred-roundabouts).

**Zurich and London:** Zurich: 7 km; London: 11 km after inference.

**Examples:**

- `f4239e70-369d-4966-a776-f1736c4a157c` (w349861251);
- `79591942-563b-4b79-85f9-caa7bf921993` (w8657557).

**Routing:** Valhalla drives a roundabout slower, doesn't charge its turns as turns, and says "take
the third exit". Without the flag, a roundabout is a ring of sharp turns.

**Fix:** Schema. A roundabout flag.

**Issues:** OvertureMaps/schema#349 (the one-way half).

**Confidence:** High.

### 26. Lane counts

**Wrong:** OSM's `lanes` has nowhere to go.

**Lost in:** Schema.

**This build:** Writes one lane.

**Size:**

- Massachusetts: 7,101 km differ, 5,392 km of them two lanes read as one;
- lower 48: 418,000 km that OSM gives more than one lane.

**Zurich and London:** Zurich: 192 km; London: 380 km.

**Examples:**

- `a0aefdab-a314-4818-9112-a7f020dbbc8a` (w9199388);
- `0ebd556d-9bb3-4bf4-b0aa-94af19b345ba` (w569407087);
- `3cf7ec31-208e-4728-8c70-5760eeaf2e3f` (w9636997).

**Routing:** Valhalla uses lanes in its turn costs and guidance. We haven't measured what losing
them changes in routes.

**Fix:** Schema. Lane counts, and later lanes.

**Issues:** OvertureMaps/schema#287 (lanes, on hold).

**Confidence:** High for the size; the effect on routes is not measured.

### 27. Whether a path is shared

**Wrong:** OSM's `segregated` has nowhere to go.

**Lost in:** Schema.

**This build:** Treats cycleways as bike lanes of their own, as Valhalla does without the tag.

**Size:**

- Massachusetts: 962 km of shared cycleways;
- lower 48: 39,000 km.

**Routing:** Valhalla treats a cycleway as a bike lane of its own unless it is tagged as shared with
people on foot.

**Fix:** Schema.

**Issues:** None.

**Confidence:** High.

### 28. Shoulders

**Wrong:** OSM's `shoulder` has nowhere to go.

**Lost in:** Schema.

**This build:** Nothing.

**Size:** Massachusetts: 950 edges, 86 km.

**Examples:**

- `2d317079-d381-47e0-9583-58ce0a36e4fc` (w9499583);
- `0e8e3d11-9e01-423a-b388-051de0452906` (w17194612).

**Routing:** Valhalla's bike routes prefer roads with a shoulder.

**Fix:** Schema.

**Issues:** None.

**Confidence:** Medium.

### 29. Drive-throughs

**Wrong:** OSM's `service=drive-through` has nowhere to go.

**Lost in:** Schema.

**This build:** Treats them as ordinary service roads.

**Size:**

- Massachusetts: 211 km;
- lower 48: 8,400 km.

**Examples:**

- `f36b763b-1ad4-48dc-8140-b2e4d74cd3df` (w9379854);
- `99c81e26-9113-40df-a7d7-8bfa5e432b90` (w568045036).

**Routing:** Valhalla keeps through traffic out of drive-throughs.

**Fix:** Schema. A subclass.

**Issues:** None.

**Confidence:** High.

### 30. Ferry crossing times

**Wrong:** OSM's `duration` on ferry routes is dropped.

**Lost in:** Schema.

**This build:** Nothing.

**Size:**

- Massachusetts: 59 of the 83 matched ferries have a duration in OSM;
- Boston: the one walking trip that differs takes another harbour ferry.

**Example:** `f570034c-ae8f-4031-a12c-e946d221deff` (w71493738).

**Routing:** Valhalla uses a default ferry speed instead of the timetable.

**Fix:** Schema. A travel time on water segments.

**Issues:** OvertureMaps/schema#711.

**Confidence:** High.

### 31. Signals, stops and gates are not linked to roads

**Wrong:** These are base-theme points with no link to a segment or connector. Which way a sign
faces is only in `source_tags`.

**Lost in:** Schema.

**This build:** Matches each point to the road vertex at the same coordinates. In releases, nearly
all sit exactly on one. See [findings](findings.md#signals-stops-and-gates).

**Size:** Massachusetts, counting roads in the direction of travel:

- 10,735 end at a signal in OSM's build and 10,447 here, 10,325 in both;
- stops: 47,350 and 45,989;
- give-ways: 1,372 and 1,355;
- gates: 31,275 and 31,247 nodes, 100 of the shared ones with different access.

**Zurich and London:** Zurich: 1,698 roads end at a signal in OSM's build and 1,659 here. London:
6,855 in OSM's build and 8,165 here. We haven't looked into why London has more here.

**Routing:** For motor traffic, Valhalla 3.9.3 adds 2 seconds at a signal and nothing at a stop sign.
Signals also make a few kinds of turn less attractive, such as one across oncoming traffic onto another
class of road. So where a signal is missed, times are too short and some turns look easier than they are.
A stop sign should count in those turns too, but Valhalla looks at the sign at the far end of the road
you arrive on, not the one at the junction. We saw both on a small made-up junction. So a missed stop
sign hardly changes routes. `SIGNS=1` corrects that: see
[findings](findings.md#turns-at-stop-signs-and-signals).

**Fix:** Schema. A link from the point to its connector, and which way it faces.

**Issues:** OvertureMaps/schema#83.

**Confidence:** High.

### 32. Sidewalks and street lighting

**Wrong:** OSM's `sidewalk` and `lit` on roads have nowhere to go. Sidewalks mapped as lines of
their own are segments, and are not affected.

**Lost in:** Schema.

**This build:** Nothing.

**Size:**

- Massachusetts: 817 km of sidewalk on the right and 767 km on the left; 3,116 km lit;
- lower 48: 50,000 km of sidewalk on the right and 43,000 km on the left; 90,000 km lit.

**Zurich and London:** London: about 2,000 km of sidewalk on each side, and 5,534 km lit. Zurich:
about 140 km and 2,733 km.

**Examples:**

- sidewalk: `abbd987e-b1dd-44d4-aeb3-77a3794085f6` (w9389290);
- lit: `8cf53bfa-0a28-4532-9030-98724d533edb` (w186723691).

**Routing:** Valhalla's walking routes can prefer roads with a sidewalk. Walking and bike routes can
prefer lit ways when asked.

**Fix:** Schema.

**Issues:** None.

**Confidence:** High.

### 33. Elevators and parking

**Wrong:** OSM's build has elevator, parking and building-entrance nodes, and ours has none.

**Lost in:** Schema for elevators: `infrastructure` has no class for them, and no point in the
Massachusetts data is tagged `highway=elevator`. Parking has a class, and we haven't checked it.

**This build:** Reads signals, stops, give-ways, gates and other barriers, toll booths, border controls
and motorway junctions.

**Size:** Massachusetts: 98 elevators, 160 parking nodes, 1 building entrance.

**Zurich and London:** Zurich: 155 elevators and 450 parking nodes; London: 363 and 242.

**Routing:** Wheelchair and walking routes through stations; parking for routes that combine driving
and walking.

**Fix:** Schema: a class for elevators.

**Issues:** None.

**Confidence:** Low.

## Guidance only

### 34. Turn lanes

**Wrong:** OSM's `turn:lanes` has nowhere to go.

**Lost in:** Schema.

**This build:** Nothing.

**Size:** Massachusetts: 18,976 roads in the direction of travel have turn lanes in OSM's build and
none here. That counts 13,699 ways in OSM. Neither build has lane connectivity.

**Zurich and London:** Zurich: 3,059; London: 2,950.

**Examples:**

- `94b43feb-bf15-403f-81b1-ef70c5b39bed` (w411209047);
- `0f4117ef-7bf6-47bf-892b-c0272f857768` (w758276831);
- `e949331a-c04d-45c7-949b-f722b030461d` (w657687593).

**Routing:** There is no lane guidance ("use the left two lanes").

**Fix:** Schema. Lanes.

**Issues:** OvertureMaps/schema#287.

**Confidence:** High.

### 35. Which way a numbered route runs

**Wrong:** Overture's routes carry the number but not the direction (OSM route relations'
`direction` and roles).

**Lost in:** Schema.

**This build:** Writes the number alone.

**Size:**

- Massachusetts: 1,922 km of motorway is numbered "I 95" here and "I 95 North" in
  OSM's build. Route numbers differ in some way on 2,424 km.
- Lower 48: 97,000 km differs only by the direction, 84,000 km of it motorway.

**Examples:**

- `1c997c4a-49fa-45c5-96fe-4338f7cae223` (w101956766);
- `e1595cf2-8217-4c71-80de-d38c5aa10bff` (w101956821).

**Routing:** Valhalla names a highway leg "I 95 North" and says so in its instructions.

**Fix:** Schema. A direction on route references.

**Issues:** None.

**Confidence:** High.

### 36. Exit numbers

**Wrong:** OSM's `junction:ref`, the exit number on a link road, has nowhere to go. What Overture has is
the number on the junction point, `ref` in its `source_tags`. That isn't enough where a ramp splits:
Valhalla uses a point's number only for a ramp leaving a main road, not at a fork.

**Lost in:** Schema.

**This build:** Takes exit numbers and names from `motorway_junction` points. Where the point has
`ref:left` and `ref:right`, it puts each on the road that leaves on that side, going by the shape of the
roads. Valhalla's own OSM build doesn't read those two tags: it gets these numbers from `junction:ref`.

**Size:** Massachusetts: 1,824 exits have the same number in both builds, up from 1,719 before this build
read the two tags.

- 321 are numbered in OSM's build and not here. All of them get it from `junction:ref`. The junction
  point has no number for 149 of them, and only a plain `ref` for 168.
- 60 more have different numbers, such as "46" here and "48" in OSM's build. There too, OSM's comes from
  `junction:ref`, and the point says something else.

**Zurich and London:** Zurich: all 59 exit numbers are the same. London: 4 are, and 3 are missing here.

**Examples:**

- `e13f5a02-f7e2-4f0f-acda-a498c819fa06` (w5569591, `junction:ref=5W`);
- `28b924d5-7a15-4028-8494-5dc5a0894016` (w5570609);
- the junction point `159a64c0-be88-3c7f-811a-547d97d2beb0`, with `ref=1A-1B-55`, `ref:left=1B-55` and
  `ref:right=1A`, at the start of `663c2b40-df2c-46e7-bad7-2d5c9e83d622` (w9575394).

**Routing:** Instructions say "take the exit" without its number.

**Fix:** Schema: an exit number on segments or connectors.

**Issues:** OvertureMaps/data#355.

**Confidence:** High.

### 37. A road's own number

**Wrong:** A road's own number is dropped where no route relation carries it: OSM's `ref` on forest,
BLM and county roads.

**Lost in:** Pipeline, bug.

**This build:** Nothing. Where a route does carry the number, this build adds the letters from the route's
network. County roads used to get the state's: county road 7 (`US:MN:Itasca:CSAH`) read "MN 7", and so did
162,000 km in the lower 48 that OSM numbers "CR". They now read "CR 7". On 650 km the state's letters
still come first, mostly before a CR number that is right, as in "US 66;CR 66". That count renames the
roads of the lower 48 build; the tiles themselves are from before the change.

**Size:**

- Lower 48: 576,000 km has a number in OSM's build and none here, 164,000 km of it tracks. On 83,000 km,
  half of it tracks, the number was all the road had: here it has no name either. (An earlier version
  of this entry gave only that second figure, as 77,000 km.)
- Massachusetts: part of the 2,424 km in gap 35; we haven't split it out.

**Zurich and London:** London: route numbers differ on 641 km, mostly A-roads that have a number in
OSM's build and none here, such as the A406 (41 km).

**Germany:** 72,329 km has a number in OSM's build and none here, 30,000 km of it district roads such as the
K 8391. On 39,755 km the road has no name here either; mostly the number was all it had.

**Example:** `cdb0ad7b-07f4-437c-8957-cf866e35e536`, from OvertureMaps/data#459.

**Routing:** Guidance says "turn right" instead of "turn right onto FR 672", and the road can't be
searched for by number.

**Fix:** Pipeline. Use the way's `ref` where no route carries it.

**Issues:** Reported. OvertureMaps/data#459.

**Confidence:** High.

### 38. Guide signs

**Wrong:** Signs differ both ways in Massachusetts:

- 251 "toward" signs and 112 "branch" signs are in OSM's build and not here;
- 782 "toward" signs are here and not in OSM's build.

**Lost in:** Not checked. Our extra signs may be destinations repeated at connectors where the turn
can't be made, which is about 40% of them in Boston (see [findings](findings.md#overture-data)).

**This build:** Writes signs from `destinations`.

**Size:** As above. 1,824 of the 1,884 exit numbers in both builds, and 4,714 of 4,715 exit branch
signs, have the same text.

**Zurich and London:** Zurich: 250 "toward" signs in OSM's build and 261 here; London: 109 and 99.

**Routing:** Instructions name the wrong road or none.

**Fix:** Not known yet.

**Issues:** None.

**Confidence:** Low.

### 39. A weight limit by axles wipes all access rules

**Wrong:** A road with a weight limit that depends on the number of axles, such as
`maxweight:hgv:conditional=20 st @ (axles=2); 27 st @ (axles=3)`, comes out with no access rules at all.
The one-way goes too, and so do bans for trucks, bikes and people on foot. One such OSM way does this to the
whole segment it is joined into. Other tags go with missing rules in the same way:

- Two limits of one kind on the whole segment, such as `maxweight` and `maxweight:hgv_articulated`: 389 of 389
  segments with these two. On only part of a segment, the two limits come out right, unless another tag in
  this list is there too.
- A condition for trailers, such as `maxweight:hgv:conditional=80000 lbs @ (trailer)`: 654 of 655.
- `oneway:bicycle=yes` on only some of the ways in a segment: 723 of 727. With only `no`: 1 of 1,448.
- `destination:ref=401 East/est`, on ten ramps in Ontario.

A separate bug: `oneway=-1` on only some of the ways gives no one-way rule, though other rules stay. It is
missing on all 289 such segments (52 km, 28 km of it for cars), and there on all 7,252 where the whole segment
has it. Example: Ockers Drive, New York, `16f95746-8c67-43af-b23d-9ece3865bff0` (w20239500).

**Lost in:** Pipeline, bug.

**This build:** Has nothing to go on, so the road is open both ways to everyone.

**Size:** In the lower 48 build, none of the 574 segments with a condition on a size limit has access rules.
That makes 134 km of one-way road two-way for cars, 100 km of it motorway, mostly in Kentucky. The other causes
in the list add about 116 km.

**Examples:**

- Western Kentucky Parkway: `8cbcfe04-7753-4285-8877-434103a97d3e` (w163976013), 26 km.
- US 25E through the Cumberland Gap Tunnel: `562e12b2-7d6a-4421-b30a-ab62a413c611` (w42114488).

**Routing:** Cars and trucks can be sent the wrong way down a motorway. Limits go missing too. The road into the
Cumberland Gap Tunnel has `maxwidth=8'6"`, which turns away Valhalla's default truck (2.6 m wide) on OSM's build
but not on ours, so one truck trip takes 28% less time here.

**Also in Germany:** `maxweight:conditional=none @ (psv)`, no limit for buses, does the same. The K 26 in Hamm has a limit
of 2.8 t in OSM and no rule at all here: `8f9b9b70-a021-4d84-902c-06df3a9bb6b6` (w434793985).

**Fix:** Pipeline. Drop the one rule that can't be written, and keep the others.

**Issues:** None.

**Confidence:** High.

### 40. A closed middle lane closes the road

**Wrong:** `access:lanes:both_ways=no` and `access:both_ways=no` say that nobody may drive in the middle
lane, the one between the two directions. They become `denied` with no condition, which closes the whole road.

**Lost in:** Pipeline, bug.

**This build:** Closes the road, as the rule says. The rule looks the same as one for a closed road.

**Size:** Lower 48: 548 OSM ways, about 44 km, nearly all short pieces of trunk and primary roads.
Worldwide, 243 km has such a rule.

**Examples:**

- US 54, Guymon, Oklahoma: `d6eab318-9752-4d2c-90e0-a5da3e9a5944` (w299596947), 39 m.
- US 70, Durant, Oklahoma: `72f9aa5b-6568-4697-8333-e2bd233ed664` (w1077589611).
- North Mississippi Avenue, near Atoka, Oklahoma: `87994e02-0731-4453-ba20-7049eb521e8d` (w442132340).

**Routing:** A closed piece of 40 m sends long trips another way. It is the main cause in 9 of the 204 long
trips across the lower 48, of 720, that take another route for over 5% of the way: 8 by car and 1 by bike. In
Germany it is the main cause in 3 of 71. One can't use the B 27, B 31 and B 500 through the Black Forest, which are
closed here at eight places.

**Fix:** Pipeline. Leave out rules for the `both_ways` lane, or give the schema a way to say which lane.

**Issues:** OvertureMaps/data#339 (`access:both_ways=no` only, closed).

**Confidence:** High.

### 41. Advisory speeds on ramps

**Wrong:** `maxspeed:advisory`, the yellow sign on a ramp or a sharp bend, has nowhere to go.

**Lost in:** Schema. `speed_limits` holds only legal limits.

**This build:** Drives the ramp at the default for its class, mostly 84 or 89 km/h.

**Size:** Lower 48: 9,236 km, of which 7,352 km are ramps, where OSM's build drives at another speed.

**Example:** `1b9236ba-7a7f-4d6b-a21d-e26458c30316` (w8625600).

**Routing:** Ramps look faster than they are, so trips with many interchanges come out too quick.

**Fix:** Schema. An advisory speed beside the limit.

**Issues:** None.

**Confidence:** High.

### 42. Farm-only roads are open to everyone

**Wrong:** `motor_vehicle=agricultural`, the sign "farm traffic only", gives no rule at all. The same goes for
`vehicle`, `access`, `motorcar` and `hgv`, and for lists such as `agricultural;forestry`. `forestry` alone does
come through.

**Lost in:** Pipeline, bug. The schema has the purpose `to_farm`, but the converter looks for `agriculture`,
which OSM doesn't use.

**This build:** Has nothing to go on, so the road is open.

**Size:** Germany: 69,833 km is closed to cars in OSM's build and open here, 67,126 km of it tracks and 1,384 km
residential or unclassified roads. Another 4,570 km is closed only to trucks. That is 94% of all road that is
closed to cars in OSM's build and open here.

**Examples:** Three with the sign for farm traffic in OSM (`DE:260` with `1026-36`):

- Mehlsdorf, Brandenburg: `56235c24-a0d5-4b4e-b0af-a07de6aaba08` (w87788055).
- Near Leipzig: `17ab2c8a-84ee-4b29-b317-d06fdebf18b8` (w32995555).
- Stangenweg, near Paderborn: `6416b040-4062-4c12-9470-88b0d23fad45` (w36479334).

**Routing:** Cars are sent down farm roads they may not use. From one end of the Mehlsdorf road to the other
is 0.9 km here and 6.2 km on OSM's build. It is the main cause in 7 of the 71 long car and truck trips in Germany
that differ, and in 6 of the 58 bike trips: `access=agricultural` closes a track to bikes too.

**Fix:** Pipeline. Read `agricultural` as `to_farm`, deny everyone else, and split lists at the semicolon.

**Issues:** Reported.

**Confidence:** High.

### 43. A rule for one kind of vehicle applies to everyone

**Wrong:** When part of an `access:` key isn't known, it is left out and the rest is used.
`access:N3=destination` means "heavy trucks over 12 t only with business here". It comes out as `allowed` when
`at_destination`, for everyone. `access:winter=no` closes the road all year.

**Lost in:** Pipeline, bug. Gap 40 has the same cause. Keys that start with a mode, such as
`motor_vehicle:winter`, are skipped, which is right.

**This build:** Follows the rule: the road counts as open to local traffic only, and through trips avoid it.

**Size:** Worldwide, 1,809 km has a rule from such a key. 967 km of that is `access:N3=destination`, all in Germany,
mostly federal and state roads. 243 km is gap 40, and 127 km is `access:winter=no`.

**Examples:**

- B 209 in Germany: `db3c124f-433b-485e-80cf-4ee9a78b44b2` (w220113783), 2.5 km.
- L 1076 in Germany: `a36ecc9d-07ee-4597-be99-0060a21b27a2` (w93056358), 3.2 km.

**Routing:** In Germany it is the main cause in 7 of the 71 long car and truck trips that differ. One takes
20 minutes more.

**Fix:** Pipeline. Drop a rule when part of its key is unknown.

**Issues:** None for this wider form.

**Confidence:** High.

### 44. Closures with a day or a public holiday are dropped

**Wrong:** `no @ (Nov-Apr)` mostly comes through, but `no @ (Nov 15-Apr 15)` never does. Rules that name public
holidays (`PH`) are often dropped too: `no @ (Sa,Su,PH)`.

**Lost in:** Pipeline, bug. A hyphen after a day is read as the start of an offset.

**This build:** Has nothing to go on, so the road is open all year.

**Size:**

- Alps, streets and larger roads: none of 493 segments, 264 km, with a day in the date have the rule. Of 357
  with whole months, 254 do.
- Germany: of 164 km with an access rule that names holidays, 46 km has a rule with a time.

**Examples:**

- D 902 below the Col de l'Iseran, France, closed from 2 November to 31 May:
  `c2e72761-89ee-41d5-8e80-05affc0128c2` (w25587399), 16.9 km.
- L 3108, Germany, closed to motorcycles on weekends and holidays: `ebb254df-0187-4cb8-902b-c0a3536ad107`
  (w163585794), 2.7 km.

**Routing:** In winter, trips are sent over closed passes. We haven't built the Alps, so no trip shows it here.

**Fix:** Pipeline. Read dates with a day, and `PH`. When a second condition isn't known, as in
`no @ (Apr 14-Oct 31 AND stationary_noise>95)`, drop the rule whole, or a ban on loud motorcycles becomes one on all.

**Issues:** None for the dates.

**Confidence:** High.

### 45. Times are run together

**Wrong:** Commas and spaces go missing from `during`. `Mo-Fr 08:15-09:15,14:45-15:45` comes out as
`Mo-Fr08:15-09:1514:45-15:45`, and `We,Sa 09:00-15:00` as `WeSa09:00-15:00`. That isn't valid in OSM's syntax for
opening hours, which the schema names as the format.

**Lost in:** Pipeline, bug.

**This build:** Hands the text to Valhalla's own reader. It rejects a few, such as `SaSu`. We haven't checked that
it reads the others right.

**Size:** Worldwide, 42,616 of the 129,080 segments with a timed rule: 11,785 have lost a comma, and 38,810 the space
after the days. Many have both.

**Examples:**

- Southfield Cottages, London: `00a7ed67-6f8a-4bef-a3d8-e97d60182cc4` (w22672092), local traffic only at school
  times.
- Bismarckplatz, Ulm: `008c76ae-2e84-44ec-8ca2-a676f196d6f6` (w328972785), 30 km/h at night.

**Routing:** A reader that follows the format can't read the rule, so bans and limits at certain times are lost.

**Fix:** Pipeline. Keep the commas and spaces.

**Issues:** Reported.

**Confidence:** High for the data. The effect on routes isn't measured.

### 46. Weight limits lose their exceptions

**Wrong:** `maxweight=3.5` with `maxweight:conditional=none @ destination` lets heavier trucks in if they have
business there. The limit comes through, but the exception doesn't.

**Lost in:** Pipeline, bug.

**This build:** Applies the limit to every truck. Valhalla's OSM build does the same, so the comparison doesn't show
it.

**Size:** Germany: 1,741 km has such an exception, for local, delivery or farm traffic. 1,536 km of it has a weight
rule, and at most 48 km has the exception too. 437 km has a limit in `maxweightrating`, and 427 km of that has no
weight rule at all.

**Examples:** `2fc35f41-3e79-4507-afda-6309a2affd6b` (w59389627, 3.5 t except farm and forest traffic) and
`9c49764e-9b7d-441d-9bf6-8cf1be5ed8d5` (w45198443, 4 t with the same exception).

**Routing:** Deliveries can't reach addresses they may go to.

**Fix:** Pipeline. Add an `allowed` rule with the purpose after the limit.

**Issues:** Reported.

**Confidence:** High.

### 47. Cycleways a sign makes compulsory

**Wrong:** `bicycle=use_sidepath` says that bikes must use the cycleway beside the road, not the road. No rule comes
out.

**Lost in:** Pipeline, choice. `denied` for `bicycle` would say most of it, but someone has to decide: some bikes may
still use the road.

**This build:** Lets bikes on the road as on any other. Valhalla's OSM build lets them too, but avoids it.

**Size:** Germany: 22,463 km of road, mostly primary, secondary and tertiary.

**Example:** B 252, `0aea7426-6930-494c-ac41-e0298a1a0243` (w53033964), 3.5 km.

**Routing:** Bikes can be sent along main roads they aren't allowed on. In Germany it is the main cause in
none of the 58 bike trips that differ, and adds over 10% of the difference in 5.

**Fix:** Pipeline, once it is decided how to write it.

**Issues:** None.

**Confidence:** High for the size.

### 48. No speed limit, and walking pace

**Wrong:** `maxspeed=none`, as on much of the Autobahn, gives no speed rule, so it looks the same as a limit nobody
has mapped. `maxspeed=walk` gives none either.

**Lost in:** Schema. `speed_limits` needs a number.

**This build:** Uses the default for the class. On 5,841 km that is the same 105 km/h that OSM's build uses. On
526 km it is 89 instead of 105.

**Size:** Germany, matched roads only: 6,700 km without a limit and 262 km at walking pace.

**Example:** A 81, `79445850-ac39-4c63-86ff-94b17ba0f7e8` (w6137892).

**Routing:** Little change for this build. A map that shows limits can't tell "no limit" from "not known".

**Fix:** Schema. A way to say that there is no limit.

**Issues:** None.

**Confidence:** High.

### 49. The one turn a sign allows gets banned

**Wrong:** `only_right_turn` allows one turn. Where the allowed road runs on past the junction as one segment,
Overture often bans the half you may turn into, and leaves the other half open.

**Lost in:** Pipeline, bug.

**This build:** Follows the bans as they are.

**Size:** Of 573,054 "only" restrictions we could judge, 24,022 have an allowed road that runs on past the
junction. In 9,580 of those (40%) the allowed turn is banned, and in 9,501 the forbidden one is open. The ban
nearly always sits on the longer half. Most: Russia 1,914, US 1,613, Germany 1,116. 8,932 start on a service road,
such as a car park exit. The restrictions are OSM's of 2026-07-06.

**Examples:**

- `7c1b43a3-a084-4cfb-b26d-ecb5d1b38fca`, an exit in Missouri (relation 8293912);
- `c5076d46-e416-45dd-84d7-354c9a72c154`, an exit in Ohio (relation 10553037);
- `53b3ad1c-c941-4971-8f9d-516c199551b6`, Paul-List-Straße in Leipzig (relation 6040374).

**Routing:** Mostly at the start of a trip: a car leaves by the turn the sign forbids. Effect on routes not measured.

**Fix:** Pipeline. Take the allowed half from the OSM way in the restriction.

**Issues:** Reported.

**Confidence:** High.

### 50. Speed limits written as a name are dropped

**Wrong:** `maxspeed=RU:rural` means the legal limit outside towns. It gives no speed limit.

**Lost in:** Pipeline, choice. Someone has to decide whether to write the number or keep the name.

**This build:** Uses the default for the class.

**Size:** 152,510 km has such a value, and 135,529 km of it no speed limit at all: Russia 70,586, Romania 49,959,
Belarus 6,023, Serbia 5,452. Another 63,159 km has only the kind of limit, as in `maxspeed:type=DE:rural`, and no
number.

**Examples:**

- `6c344e30-3572-4b32-b40b-400bed522e3b` (w475336441, `RU:rural`);
- `c9c9a841-d6c5-48b5-b38f-bbaab2df53f6` (w342536012, `RU:urban`);
- `326252a6-f056-49a3-8e1a-bb0001f58220` (w224238538, `RO:trunk`).

**Routing:** Times rest on the default speed of the class. Effect on routes not measured.

**Fix:** Pipeline. Write the legal speed, or keep the name so that a table of legal speeds can be used.

**Issues:** Reported.

**Confidence:** High.

### 51. Winter roads are open all year

**Wrong:** `winter_road=yes` and `ice_road=yes` mark roads over frozen ground, rivers and lakes. In Overture they
look like any other road.

**Lost in:** Schema. `during` could hold months, but OSM gives none for these roads.

**This build:** Uses them all year. Valhalla's own build doesn't read these tags either, so a comparison doesn't
show it.

**Size:** 73,489 km: Russia 60,538, Canada 8,343, Antarctica 2,827. 37,815 km of it is classed as an ordinary road.
Only 39 km has a rule with a time.

**Examples:**

- `2ec0349f-97b4-42c7-a954-a114fe94dbc7` (w208010768, a tertiary road of 10.4 km);
- `cdd9b157-d31c-485e-808a-4a37c24c2698` (w228025277, Vertikos to Raskino);
- `a172b751-c2d4-4f30-97a7-04465b50a05b` (w655223498).

**Routing:** In summer, a route can use a road that isn't there. Effect on routes not measured.

**Fix:** Schema, a road flag for seasonal roads. Then the pipeline.

**Issues:** None.

**Confidence:** High.

### 52. Motor roads look open to bikes and walkers

**Wrong:** `motorroad=yes` marks a road for motor vehicles only, like a German Kraftfahrstraße. Overture says
nothing about it.

**Lost in:** Pipeline, choice. The schema can hold `denied` for `bicycle` and `foot`. OSM only implies it.

**This build:** Lets bikes and walkers use them where no other rule keeps them out.

**Size:** 80,455 km has the tag. On 61,377 km, motorways not counted, no rule keeps bikes out: China 14,714, France
8,414, Argentina 7,615, Germany 7,300.

**Examples:**

- `02d37c3c-7f22-4909-9cd9-4230aa64425b` (w127254474, N 2, France);
- `600aaede-dc5e-4df7-b448-dccb7dd80c35` (w783404417, Rocade Minière, France);
- `783a5236-140f-4a83-92b0-c27897273066` (w32110233, SS 17, Italy).

**Routing:** A bike route can use a road closed to bikes. Effect on routes not measured.

**Fix:** Pipeline, once it is decided whether Overture should write what OSM implies, as in [gap
9](#9-one-way-that-osm-only-implies-is-dropped).

**Issues:** None.

**Confidence:** Medium. Who may use these roads differs by country.

### 53. Closures and speeds that depend on the weather are dropped

**Wrong:** `access:conditional=no @ (wet)` closes a road after rain, and `maxspeed:conditional=100 @ wet` or `80 @
winter` lowers its limit. Neither comes through.

**Lost in:** Schema. `when` has times but no weather.

**This build:** Nothing: the data doesn't say.

**Size:** Closed when wet: 4,509 km, 4,428 of it in Australia; 4,089 km has no access rule at all. Slower in rain,
snow or winter: 16,182 km, most in France (5,469), Finland (4,247) and Serbia (2,886).

**Examples:**

- `3bf4d539-3ad0-411f-a80b-fa6f7f628081` (w203335788, Dunsandle Road, closed when wet);
- `d3c1878f-a062-4e87-9d02-a5b8b07e41f5` (w10676980, 100 instead of 110 when wet);
- `96fc44cc-2514-4112-8a34-da52f8b7410c` (w76095104, 80 instead of 100 in winter).

**Routing:** A router can't even warn that the road may be closed. Effect on routes not measured.

**Fix:** Schema. A condition for weather, or a mark that a condition exists.

**Issues:** None.

**Confidence:** High.

### 54. Roads for four-wheel drive only look like any other

**Wrong:** `4wd_only=yes` has no place in Overture.

**Lost in:** Schema.

**This build:** Sends any car there. Valhalla's own build doesn't read the tag either.

**Size:** 102,062 km: Australia 29,314, US 21,057, Nicaragua 19,998. 31,066 km is classed as an ordinary road,
63,912 km as a track. Another 36,289 km is `4wd_only=recommended`.

**Examples:**

- `5191b9f7-062f-43b4-88e8-a1dbf4832667` (w357517715, Elk Ridge Road, Utah);
- `47831ea3-4095-4563-b0b9-cd3ba6999aee` (w1173191066, Nicaragua);
- `58af6397-b448-4fb7-9bf9-a07432127614` (w1395505915, Nicaragua).

**Routing:** An ordinary car can be sent down a road it can't drive. Effect on routes not measured.

**Fix:** Schema, together with [track grade](#19-how-rough-a-track-is).

**Issues:** None.

**Confidence:** High.

### 55. Mopeds, trailers and other vehicles have no rules

**Wrong:** Rules and speed limits for these vehicles are dropped.

**Lost in:** Schema. `mode` has no moped, trailer, coach, van, taxi or horse.

**This build:** Mopeds follow the rules for motor vehicles. Trailers get the speed limit of a car.

**Size:** Mopeds banned or sent to the cycleway: 40,996 km, 30,234 of it in the Netherlands. Speed limits for
trailers, coaches, vans and taxis: 61,423 km, most in Poland (29,511) and the US (10,885). Bans for such vehicles:
21,175 km. `horse=no`: 396,877 km.

**Examples:**

- `6b1db4c6-ef47-4c32-a80b-8db1bc8d6f22` (w6351818, `moped=no`, Netherlands);
- `9b4539f1-8f33-407f-b214-b3b3ae203ff3` (w420051812, `maxspeed:trailer=70`, Poland);
- `59bc7014-66ba-4949-9fb3-220bcb93f235` (w489166852, `maxspeed:towing=55 mph`, US 395).

**Routing:** Moped routes in the Netherlands can use roads closed to mopeds. Effect on routes not measured.

**Fix:** Schema. `moped` first.

**Issues:** None.

**Confidence:** High.

### 56. Surfaces the conversion doesn't know become "unknown"

**Wrong:** `surface=concrete:lanes`, `chipseal`, `unhewn_cobblestone`, `rock` and many others come out as
`unknown`, though the schema has a value that fits.

**Lost in:** Pipeline, bug.

**This build:** Treats `unknown` as if no surface were given.

**Size:** 96,127 km of the 31.4 million km with a surface: Germany 14,205, US 7,383, Antarctica 6,381, Russia
4,683. Twelve ordinary values make up 45,824 km. `ice` and `snow`, 13,621 km, go with [winter
roads](#51-winter-roads-are-open-all-year).

**Examples:**

- `f2e46916-bc58-44b0-8b69-471a434c5deb` (w26717679, `concrete:lanes`, Germany);
- `6a77fdfd-4d87-4593-bf51-212bbebbec70` (w96109290, `concrete:lanes`, Germany);
- `9f111346-3a64-4810-9d64-365295e2d181` (w631669270, `concrete:lanes`, Java).

**Routing:** Changes the cost for bikes. In several long bike trips in Germany `concrete:lanes` was over 10% of the
difference. Elsewhere not measured.

**Fix:** Pipeline. Map the common values.

**Issues:** None.

**Confidence:** High.

### 57. Conditions on weight or size without a unit are dropped

**Wrong:** In `maxspeed:hgv:conditional=75 @ (weight>7.5)` the weight has no unit. In OSM that means metric tons,
but the rule is dropped. With `7.5 t` it comes through.

**Lost in:** Pipeline, bug.

**This build:** Nothing: the data doesn't say.

**Size:** 20,368 km, 16,384 of it speed limits for trucks: Chile 6,861, France 5,639, Austria 1,792, Luxembourg
1,727, Belgium 1,603.

**Examples:**

- `5739236a-9d89-44f2-bced-6f4bb751a395` (w28364133, N 12, Luxembourg);
- `dbd5e544-e105-4571-bcd4-fe91b32308cd` (w164330925, N 27, Luxembourg);
- `0c138b8c-b734-4424-93d3-9c88c3d291c6` (w708240601, Ruta 23, Chile).

**Routing:** Trucks look faster than they may drive. Effect on routes not measured.

**Fix:** Pipeline. Use OSM's default units: metric tons and metres.

**Issues:** None.

**Confidence:** High.

### 58. Weight limits by permitted weight aren't read

**Wrong:** `maxweightrating` is the permitted weight on a sign, and the usual tag for the 7.5 t sign in Great
Britain. It gives no rule.

**Lost in:** Pipeline, bug.

**This build:** Nothing: the data doesn't say. Valhalla's own build doesn't read the tag either.

**Size:** 9,720 km with the tag has no weight rule from any tag: Great Britain 4,943, US 989, France 795, Germany 489.

**Examples:**

- `5152872c-5841-49f7-8259-b6dcdb22ccf3` (w23644924, Emmerson Lane, England);
- `42feb932-cb6e-44c4-97dc-5fd0a6116ae6` (w290032514, Keepers Lane, except for access);
- `04f13fa2-1203-47ef-919a-dcff6b891578` (w4000669, Stuckton Road, except for deliveries).

**Routing:** Heavy trucks can be sent down lanes closed to them. Effect on routes not measured.

**Fix:** Pipeline. A rule on `weight`, unless the schema should tell the two weights apart. About half has an
exception too: [gap 46](#46-weight-limits-lose-their-exceptions).

**Issues:** None.

**Confidence:** High.

### 59. Military and official roads look open

**Wrong:** `access=military`, `official`, `restricted`, `residents`, `service` and `staff` give no access rule, so
the road looks open to everyone.

**Lost in:** Pipeline, bug.

**This build:** Treats them as open: the data doesn't say otherwise.

**Size:** 6,048 km has such a value and no access rule at all, 3,876 km of it `military`: mostly India and the US.
About 1,070 km is classed as an ordinary road. The rest is service roads, tracks and paths.

**Examples:**

- `94e52663-7fbf-48c4-8529-82c035a5ea68` (w16260881, `military`);
- `89688c05-2d38-4ff3-a041-a7a03ef3d87a` (w151402228, `military`);
- `d6a76271-9252-4df2-81d0-99698dc61e75` (w630495933, `restricted`).

**Routing:** A route can lead through a military base. Effect on routes not measured.

**Fix:** Pipeline. Write `denied` for these values.

**Issues:** None.

**Confidence:** High.

### 60. Bicycle streets look like ordinary streets

**Wrong:** `bicycle_road=yes` and `cyclestreet=yes` mark streets made for bikes. Overture has no field for that.
The rule for cars there, such as `motor_vehicle=destination`, does come through.

**Lost in:** Schema.

**This build:** Nothing: the data doesn't say.

**Size:** 9,425 km: Germany 2,265, US 1,647, Belgium 1,284, Netherlands 584.

**Examples:**

- `b18a515e-ed96-4d45-a5a3-81c2ec46af34` (w26551977, Ringchaussee, Germany);
- `c189e4b2-156f-4843-9855-465bfb9f2546` (w800992410, Schellengrund, Germany);
- `c16991c7-a97c-4754-bf23-179b8f7fbd46` (w480270215, Veldstraat, Belgium).

**Routing:** The main cause in 2 of the 58 bike trips in Germany that differ. Elsewhere not measured.

**Fix:** Schema, with [painted bike lanes](#20-painted-bike-lanes).

**Issues:** None.

**Confidence:** High.

## What the schema has

The 26 gaps marked Schema, checked against OvertureMaps/schema main at `84ca8f8` (2026-12-17). For each: what comes
closest today, and why it doesn't hold the fact.

| # | Fact | Closest in the schema |
|---|---|---|
| 8 | People needed for an HOV lane | Travel mode `hov`. No number of people: `when.vehicle` has axles, height, length, weight and width |
| 14 | Hazardous loads, axle load | `when.vehicle` has `axle_count` and `weight` of the vehicle, not weight per axle. No mode, purpose or status for hazardous loads |
| 18 | Tolls | Nothing on segments. `infrastructure` has the class `toll_booth`, a point |
| 19 | Track grade | `road_surface`: seven materials, no quality |
| 41 | Advisory speed | `speed_limits` has `max_speed`, `min_speed` and `is_max_speed_variable`, all legal limits |
| 48 | No speed limit | `speed_limits` has `max_speed` and `min_speed`, both with a number. Leaving the rule out means not known |
| 20 | Painted bike lane | `designated` for `bicycle`. It says nothing of a lane, and access rules have no side |
| 21 | Walk your bike | `denied` for `bicycle` could say half of it: no riding. Not that you may walk it |
| 24 | Hiking difficulty | Nothing beyond `class=path` |
| 25 | Roundabout | Nothing: not in `road_flags` or `subclass` |
| 26 | Lane count | Nothing. `width_rules` is metres |
| 27 | Shared or split path | `designated` for `foot` and `bicycle` says both may use it, not whether they are kept apart |
| 28 | Shoulder | Nothing. `width_rules` counts a shoulder in the total |
| 29 | Drive-through | `subclass` has `parking_aisle`, `driveway` and `alley` for service roads |
| 30 | Ferry crossing time | Nothing: water segments have no field of their own, and `speed_limits` is only on roads |
| 31 | Signals, stops, gates | `infrastructure` has the classes. No link to a connector or segment; the facing only in raw `source_tags` |
| 32 | Sidewalk, lighting | `subclass=sidewalk` is for a sidewalk with its own line; `street_lamp` is a point |
| 33 | Elevator | Nothing: no such class in `infrastructure` or on segments |
| 34 | Turn lanes | `destinations` has the text and symbols of a sign, not the lane |
| 35 | Direction of a route | Only in words, in the route's `name`. `routes` can't be limited to a heading |
| 36 | Exit number | `destinations` labels could hold it as type `unknown`, which doesn't say it's an exit. Else only `source_tags` of the junction point |
| 51 | Winter road | `when.during` could hold months, if they were known. `road_flags` has nothing for it |
| 53 | Closed or slower when wet, or in winter | `when` has `during`, `heading`, `using`, `recognized`, `mode` and `vehicle`. No weather |
| 54 | Four-wheel drive only | Nothing. `road_surface` has materials, no quality |
| 55 | Mopeds, trailers, coaches, vans, taxis, horses | `mode` has 11 values, none of these. `motor_vehicle` covers them only as a group |
| 60 | Bicycle street | `designated` for `bicycle`, which also stands for any signed bike route |

## Not compared yet

- **Elevation:** neither build has it.
- **Time zones:** Overture has none. Both builds take them from Valhalla's own database.
- **Name translations and pronunciations.**
- **Typical speeds by time of day:** neither OSM nor Overture has them.
- **Per-country access defaults**, such as bikes on trunk roads: the schema has no place for them.
- **Reversible and alternating one-ways:** Valhalla's OSM build opens the 10 we found in
  Massachusetts both ways, as we do. So the gap doesn't show here.
- **Why 1,807 km is a cul-de-sac in OSM's build and a road here.**
- **Destination-only ways:** 348 km are destination-only in OSM's build and not here, 195 km of them
  drive-throughs (gap 29). It was 926 km before this build marked private paths.
- **Emission zones:** 328 km in Germany has a rule by fuel or emissions, such as `no @ (fuel=diesel AND emissions
  <= euro_6)`. None come through, and Valhalla doesn't use them. The zones themselves aren't on roads in OSM.
- **Vignettes:** no road in OSM has a tag for one, so they show in neither build.
- **Tolls for trucks only** (`toll:hgv`): 529 km in Germany. See gap 18.
- **Conditional speed limits** (2 edges in Massachusetts, 159 km in Germany) and **layer** (1 km): too few to matter here.

## The network that can't be reached

`checks/edges.py` finds the parts of the car network that can't be reached from the main one, in
both builds, and says why each part is cut off.

| Massachusetts | OSM's build | This build |
|---|---|---|
| Drivable | 214,549 km | 214,123 km |
| Cut off from the main network | 1,169 km | 3,264 km |
| Cut off in both | 1,120 km | 1,050 km |
| Cut off, but joined by road in the other build | 49 km | 78 km |
| Cut off, but joined by car ferry in the other build | 0 | 2,137 km |

| Zurich | OSM's build | This build |
|---|---|---|
| Drivable | 5,983 km | 5,924 km |
| Cut off from the main network | 527 km | 217 km |
| Cut off, but joined by road in the other build | 37 km | 3.7 km |

| London | OSM's build | This build |
|---|---|---|
| Drivable | 10,132 km | 9,863 km |
| Cut off from the main network | 443 km | 204 km |
| Cut off, but joined by road in the other build | 3.7 km | 7.9 km |

| Lower 48 states | OSM's build | This build |
|---|---|---|
| Drivable | 14.61 million km | 14.62 million km |
| Cut off from the main network | 63,870 km | 89,315 km |
| Cut off in both | 62,495 km | 55,548 km |
| Cut off, but joined by road in the other build | 1,375 km | 2,921 km |
| Cut off, but joined by car ferry in the other build | 0 | 30,846 km |

The lower 48 build still left out the roads flagged as abandoned (gap 16), so more is cut off there than
would be now.

Massachusetts' 78 km are 116 parts:

| Cause | Parts | Km |
|---|---|---|
| At the edge of the area, where OSM's build has more roads | 32 | 46.0 |
| Construction flag (gap 3, plus 2.6 km of I 95 in Connecticut beside such a road) | 57 | 22.5 |
| Edited in OSM since the release, most of it Braintree Hill Park | 14 | 8.4 |
| Closed to cars or to everyone in this build | 10 | 0.8 |
| Roads that meet but aren't joined | 3 | 0.2 |

To find the cause, we follow the shortest way that OSM's build has between the part and the main
network, and look at what this build has along it. For construction we also open the flagged roads as
they are in OSM's build, and see which parts that joins.

Both builds count as joined only where edges end at the same node. Only the roads' own access counts, so
turn bans, timed rules, gates and bollards don't cut anything off here.

**Roads that meet but aren't joined** are rare. In two of those three places, two connectors sit on the spot
of one OSM node, at 42.03816, -72.61741. The other is Abbott Lane, at 42.49006, -71.28936, where a connector
is missing. An earlier version of this list made this a gap of its own, with up to 0.9 km here and 3.1 km in
London. London's turned out to be gap 16, before this build kept those roads, and most of the rest roads
closed to cars. OvertureMaps/data#620 reports one in Fort Worth.

The 49,045 segments of class `unknown`, nearly all from TomTom, are left out of this build. They
would join at most 16 more parts, 4.1 km, and all of those are cut off in OSM's build too. So leaving
them out cuts off nothing that OSM connects.

## Where Overture does better than Valhalla's OSM build

These aren't gaps, but they do show up as differences when comparing with OSM.

| What | Effect |
|---|---|
| **Truck weight limits for trucks only.** Overture turns `maxweight:hgv=2.5 st` into a typed rule, "trucks over 2.5 short tons denied". Valhalla's OSM build reads only `maxweight` and its `:forward` and `:backward` forms, so it ignores the limit. It would also read the `st` unit as tonnes. | On Chestnut Hill Avenue, OSM's truck route uses a road that its own data closes to trucks. Ours goes round it. |
| **Turn bans on the side of a junction.** Valhalla's OSM build knows only which road a ban names, and Overture which side of the junction. | This build bans 150 turns that OSM's build allows, mostly where the restriction names a road that runs on through the junction. Ours may be the better ones there, except for nine that come from gap 6. In London most do: 81 of 113. We haven't checked the rest one by one. |

## Not a gap, but looks like one

- **Limits that differ by direction.** 6,258 km in Germany has a limit here and none in OSM's build, which doesn't show
  `maxspeed:forward` and `maxspeed:backward` as a limit. The speed it drives is mostly the same.
- **Bikes on trails with a mountain bike grade.** Where OSM has `bicycle=no` and `mtb:scale`, OSM's build opens
  the trail to bikes and ours doesn't: 1,669 km in Germany. Ours follows the tag.
- **Different dates.** A release's OSM data is a few weeks older than any OSM extract you compare it
  with. `checks/osm.py` marks ways added or edited since. Of the 249 turns that OSM's build bans at
  junctions or through a short road and this build doesn't, about a fifth were edited in OSM since the
  release.
- **Near ties.** Truck routes often have a long highway option and a short city option that cost
  within 2% of each other. A small difference flips the choice and doubles the distance, even
  though the cost hardly changes.
- **Loops matched the long way round.** The two halves of a loop end at the same two nodes, so one can
  be paired with the other, and its access looks reversed. `checks/edges.py` pairs only edges whose lengths
  differ by no more than 20 m or 10%, and prefers those that set out in the same place.

## Inferred roundabouts

The build looks for loops of one-way roads with these traits:

- close to a circle, with no sharp bend;
- turning the way traffic goes round (left where it drives on the right);
- joined by at least three other roads, not counting driveways, parking aisles and service roads.

It doesn't follow those roads or link roads, so circular drives, loops of houses and highway
junctions aren't taken for roundabouts. Detection is off by default. Set `infer_roundabouts = true` to reproduce this check.

**Boston:**

- 96% of the segments it marks are roundabouts in OSM (277 of 288). Most of the rest are traffic circles
  that OSM doesn't tag, such as Oak Square.
- It finds 79% of OSM's roundabout segments (277 of 350). Of the 73 it misses, 43 are ones the conversion
  leaves two-way (gap 9).
- Marking roundabouts made four more car trips take OSM's route, 194 of 200 rather than 190. No trip got
  worse.

**Lower 48:**

- 84% of the segments it marks are roundabouts in OSM (78% by length).
- It finds 49% of OSM's roundabout segments. Of those it misses, 89% are two-way in the data, so it
  finds about 89% of the roundabouts that are one-way.
- Most of the rest it marks are small residential loops, some of them traffic circles that OSM
  doesn't tag.
- Counting driveways and service roads as joining roads, as it did before, marked more loops of
  houses: only 76% were roundabouts.

A roundabout flag in the schema would make all of this unnecessary.
