# Gaps: what Overture data cannot tell a router

This is a list of what routes lose when they're built from Overture data instead of OSM. For each
gap, it says how we found it, what this build does about it, and what would fix it. Please keep it
up to date: anyone building from Overture data runs into the same gaps.

Most of these came from building the same area twice, once from an Overture release and once with
Valhalla's own build from OSM, and comparing the routes (`checks/osm.py`). The figures are for
release 2026-11-18.0 (OSM data up to 2026-10-31) against OSM of 2026-11-30, 400 trips per area: 200
by car, 60 by truck, 70 walking and 70 by bike. In the cities, car trips are up to 15 km in a straight
line; across Massachusetts, up to 200 km. Where a gap is described with an example, it's from
Boston unless it says otherwise. `checks/expected.toml` has a known-answer trip for several of them.

Trips that took the same route on both, with each build's countries and driving side from its own
boundaries (Overture's divisions, and OSM's):

| | Car | Truck | Walking | Bike | All |
|---|---|---|---|---|---|
| Boston | 193 | 55 | 68 | 57 | 373 |
| London | 190 | 55 | 70 | 60 | 375 |
| Zurich | 182 | 52 | 66 | 53 | 353 |
| São Paulo | 194 | 57 | 68 | 63 | 382 |
| Nairobi | 185 | 51 | 69 | 68 | 373 |
| Massachusetts | 194 | 57 | 68 | 67 | 386 |

Bikes differ most everywhere, mostly for the bike lanes and `bicycle=dismount` below: in London,
every way our build closed to bikes on a route OSM's build took is tagged `bicycle=dismount`.

## Not in the schema

These can't be fixed in a build: the schema has nowhere to put them.

| Missing | What routes lose | Seen in Boston | What this build does |
|---|---|---|---|
| **Tolls** on roads (OSM `toll=yes`) | Valhalla charges for entering a toll road and can avoid tolls when asked. Without the flag, the Mass Pike looks free, and car and truck routes take it where OSM's routes don't. Avoiding tolls is not possible. | 5 of the 12 car and truck differences | Nothing. Toll booths are points, and we use those, but most tolls today are gantries with no booth. |
| **Roundabouts** (OSM `junction=roundabout`) | Valhalla drives a roundabout slower, doesn't charge its turns as turns, and says "take the third exit". Without the flag, a roundabout is a ring of sharp turns. | Several routes avoided rotaries that OSM's routes used | Found from the shape of the roads: see [below](#inferred-roundabouts). |
| **Lane counts** (OSM `lanes`) | Valhalla reads them from OSM. We haven't measured yet what losing them changes. | Every road: in the lower 48, 403,000 km that OSM gives more than one lane | Writes one lane. |
| **Painted bike lanes** (OSM `cycleway=lane` and its variants) | Valhalla strongly prefers roads with a bike lane. Without them, a road like Commonwealth Avenue looks like any busy road, and bike routes avoid it. | Most of the 12 bike differences | Nothing. A separate cycleway is a segment of its own and is not affected. |
| **Walk your bike** (OSM `bicycle=dismount`) | Valhalla lets bikes use such paths at walking speed. The conversion drops the tag, so the path is left to the default for its class, which for footways is no bikes. One test trip went 6.6 km around a 30 m path. | 766 ways | Nothing. Mapping it to `allowed` would let bikes ride at full speed where signs say to walk. |
| **Ferry crossing times** (OSM `duration`) | Valhalla uses a default ferry speed instead of the timetable. | A walking trip took a different harbor ferry | Nothing. |
| **Whether a ferry takes cars** (OSM `motor_vehicle` and the like on the ferry route) | Car and truck routes can't use a car ferry. | Lower 48: 10,900 km of ferry routes that OSM's build opens to cars | Closes ferries to cars and trucks: a passenger ferry open to cars would be worse. |
| **Hazardous loads and axle load** (OSM `hazmat`, `hazmat:*`, `maxaxleload`) | Valhalla's truck routes can avoid roads closed to hazardous loads, such as tunnels, and roads with an axle-load limit. The schema has no hazmat mode, and limits axle count, not load. | Massachusetts, by `valhalla_build_statistics`: OSM's build closes 139 km to hazardous loads, 116 of them motorway, and has 68 edges with an axle-load limit. Ours has none. | Nothing. |
| **How rough a track is** (OSM `tracktype`) | Valhalla drives a track at 20 km/h for grade 1 down to 10 for grade 4, and 5 without a grade. | Zurich: 92% of its 12,800 tracks have a grade, most often grade 2 (15 km/h). With 5 km/h, 32 car trips there took much longer detours than on OSM, some over twice as long. | Drives every track at 15 km/h. That matched 23 more car trips in Zurich, and 3 fewer in Nairobi, where most tracks have no grade. Across Massachusetts, 5 of the 6 car and truck trips that took less time on Overture start or end on a track without a grade, which OSM's build drives at 2 km/h once it is slowed for dirt. |
| **Which way a numbered route runs** (OSM route relations' `direction` and roles) | Valhalla names a highway leg "I 95 North" and says so in its instructions. Overture's routes carry the number but not the direction. | Massachusetts: 2,056 km of motorway, every interstate, named "I 95" where OSM's build says "I 95 North"; lower 48: about 94,000 km | Writes the number alone. |
| **Bike route networks** (OSM bicycle route relations) | Valhalla's bike routes prefer roads on a signed bike network. | Massachusetts: 2,180 km; lower 48: 171,000 km | Nothing. |
| **Sidewalks along a road** (OSM `sidewalk`) | Valhalla's walking routes can prefer roads with a sidewalk. Sidewalks mapped as their own lines are segments, and are not affected. | Massachusetts: about 800 km; lower 48: about 50,000 km | Nothing. |
| **Street lighting** (OSM `lit`) | Valhalla's walking and bike routes can prefer lit ways when asked. | Massachusetts: 3,113 km; lower 48: 90,000 km | Nothing. |
| **Whether a path is shared** (OSM `segregated`) | Valhalla treats a cycleway as a bike lane of its own unless it is tagged as shared with people on foot. | Massachusetts: 868 km of shared cycleways; lower 48: 35,000 km | Treats cycleways as bike lanes of their own, as Valhalla does without the tag. |
| **Drive-throughs and emergency access roads** (OSM `service=drive-through`, `service=emergency_access`) | Valhalla keeps through traffic out of drive-throughs, and lets only emergency vehicles use emergency access roads. | Massachusetts: 193 km and 63 km; lower 48: 7,800 km of drive-throughs | Treats them as ordinary service roads. |

## Lost when converting from OSM

The schema could say these, but Overture's conversion from OSM loses them. The rule order, one-way,
private roads and road numbers have been reported to Overture; the others haven't yet.

| What happens | What routes lose | Seen | What this build does |
|---|---|---|---|
| **Access rules come out in the wrong order** for "last matching rule wins". For example, `oneway=yes` with `hgv=destination` becomes `denied: backward` followed by `allowed: hgv at_destination`. | Read as the schema says, trucks and bikes may go the wrong way down one-way streets, and trucks may go under low bridges. | Massachusetts: 11,284 segments open to trucks against one-way traffic, 296 to trucks over a size limit | A rule with a heading or a size limit outranks a general `allowed`. See [findings](findings.md#overture-data). |
| **Separate size limits are merged into one rule.** `maxheight=8'0"` with `maxlength=24'0"` becomes `denied` when height is over 8 ft *and* length is over 24 ft. | Read as the schema says, a vehicle that is only too tall, or only too long, may pass. | Massachusetts: 56 segments, nearly all on the Merritt Parkway, and 6 rules pairing weight with height or length | Applies each condition as its own limit. With this, Valhalla's statistics count 179 edges with a length limit, against 106 before and 193 in OSM's build. |
| **One-way for everyone, people on foot included.** `oneway=yes` becomes `denied: backward` with no mode. | Nobody may walk against the traffic. | Nearly every one-way street | Lets people on foot walk both ways, unless a rule names them. |
| **`oneway:bicycle=no` is dropped**, so streets that are two-way for bikes are one-way. | Contraflow bike lanes, a quick way through many neighborhoods. | Marshall Street, Beacon Street, Columbus Avenue and others | Nothing: the data doesn't say. |
| **One-way that OSM only implies is dropped.** `junction=roundabout`, `junction=circular` and `highway=motorway` are one-way in OSM unless tagged otherwise, but only an explicit `oneway` tag is converted. | Cars may go round those roundabouts the wrong way. These roundabouts also aren't found [below](#inferred-roundabouts), because the loop isn't one-way. | 51 roundabout segments in Boston; in the lower 48, 64,000 of the 142,000 segments that are roundabouts in OSM; 2 of 725 motorway segments in Boston | Nothing yet. |
| **Private roads read as open to all.** `access=private` becomes a single rule, `allowed` when `recognized: as_private`, with nothing denying anyone else. | Read literally, a private road is a public one. | About 4,200 such rules in Boston | Treats such a road as open only to trips that start or end on it, as Valhalla does with OSM. |
| **A road's own number is dropped** where no route relation carries it: OSM `ref` on forest, BLM and county roads. | Guidance says "turn right" rather than "turn right onto FR 672", and the road can't be searched for by number. | Lower 48: 77,000 km with a number in OSM's build and none in ours, half of it tracks | Nothing. |
| **Bare ground becomes "unpaved"**: OSM `surface=ground`, `dirt` and `earth` all come out as `unpaved`, as does `compacted`. | Valhalla reads `unpaved` as gravel, so a dirt path looks smoother than it is to bikes. | Massachusetts: 5,246 km of dirt and 1,100 km of compacted road read as gravel; lower 48: 203,000 km and 102,000 km | Nothing: the data doesn't say. |
| **Weights in the US without a unit.** `maxweight=10` means 10 tonnes by OSM's rules, and the conversion makes it 10 t. Valhalla's own build reads every US weight as short tons, so the same tag is 9.07 t there. | Our limits on those roads are 10% higher than in OSM's build. Which is right depends on the sign. | Massachusetts: 110 km | Follows the data. |
| **Timed turn restrictions are dropped** where OSM has only `restriction:conditional`, such as `no_left_turn @ (Mo-Fr 07:00-09:00)`. | A turn banned at rush hour is allowed at all times. | Massachusetts: 603 such relations, and 548 turns open to cars here that OSM's build bans at certain times. The whole lower 48 has 228 timed turn restrictions. | Nothing: the data doesn't say. |
| **A timed turn restriction with a plain tag as well becomes two rules.** `restriction=no_left_turn` with `restriction:conditional=no_left_turn @ (...)` gives one rule for all times and one with `during`. | Read as the schema says, the turn is banned at all times. Valhalla's OSM build bans it only at those times. | Massachusetts: 31 turns | Follows the data. |
| **U-turns that "only" restrictions ban are allowed.** `only_straight_on` bans every other turn, the U-turn back included, but the conversion lists only the other roads. | Cars may U-turn where only one way on is allowed. | Massachusetts: 476 U-turns open to cars here that OSM's build bans, nearly all from `only_*` restrictions. The schema can say it: Massachusetts has 2,780 other U-turn rules. | Nothing. |
| **Turn restrictions for some vehicles only are lost**: `restriction:hgv`, `restriction:bus`, and exceptions such as `except=bicycle`. | Trucks and buses may make turns banned for them, and bikes may not make some turns they are exempt from. | Massachusetts: 20 relations for trucks or buses, 119 with an exception. No turn restriction in Overture's Massachusetts data names a mode. | Nothing. |

`checks/edges.py` compares turn restrictions turn by turn. Of the 14,870 turns that OSM's build bans
for cars in Massachusetts, 12,386 are banned here too. Of the rest, 1,271 are open to cars here: the
timed ones and U-turns above, and 247 at junctions or through a short road, a fifth of them edited in
OSM since the release. The others are against one-way traffic, where a ban changes nothing, or where
the two builds' roads differ. This build bans 150 turns that OSM's build allows, mostly where the
restriction names a road that runs on through the junction. Valhalla's OSM build knows only which
road, and Overture which side of the junction, so ours may be the better ones there. We haven't
checked them one by one.

## Where Overture does better than Valhalla's OSM build

These aren't gaps, but they do show up as differences when comparing with OSM.

| What | Effect |
|---|---|
| **Truck weight limits for trucks only.** Overture turns `maxweight:hgv=2.5 st` into a typed rule, "trucks over 2.5 short tons denied". Valhalla's OSM build reads only `maxweight` and its `:forward` and `:backward` forms, so it ignores the limit. It would also read the `st` unit as tonnes. | On Chestnut Hill Avenue, OSM's truck route uses a road that its own data closes to trucks. Ours goes round it. |

## Not a gap, but looks like one

- **Different dates.** A release's OSM data is a few weeks older than any OSM extract you compare it
  with. `checks/osm.py` marks ways added or edited since.
- **Near ties.** Truck routes often have a long highway option and a short city option that cost
  within 2% of each other. A small difference flips the choice and doubles the distance, even
  though the cost hardly changes.

## Inferred roundabouts

The build looks for loops of one-way roads that are close to a circle, with no sharp bend, that
turn the way traffic goes round (left where it drives on the right), and that at least three other
roads join, not counting driveways, parking aisles and service roads. It doesn't follow those or
link roads, so circular drives, loops of houses and highway junctions aren't taken for roundabouts.
Set `infer_roundabouts = false` to turn this off.

In Boston, 94% of the segments it marks are roundabouts in OSM, and most of the rest are traffic
circles that OSM doesn't tag, such as Oak Square. It finds 81% of OSM's roundabout segments. Most
of the ones it misses are among the 51 that the conversion leaves two-way (see above). Marking
roundabouts made three more car and truck trips match OSM. Two others changed: one goes round a
roundabout the conversion left two-way, and the other is a near tie.

Across the lower 48 states, 84% of the segments it marks are roundabouts in OSM (78% by length),
and it finds 48% of OSM's roundabout segments. Of those it misses, 87% are two-way in the data, so
it finds about 88% of the roundabouts that are one-way. Most of the rest it marks are small
residential loops, some of them traffic circles that OSM doesn't tag. Counting driveways and
service roads as joining roads, as it did before, marked more loops of houses: 76% were
roundabouts. A roundabout flag in the schema would make all of this unnecessary.
