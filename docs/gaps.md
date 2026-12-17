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
| **Lane counts** (OSM `lanes`) | Valhalla reads them from OSM. We haven't measured yet what losing them changes. | Every road | Writes one lane. |
| **Painted bike lanes** (OSM `cycleway=lane` and its variants) | Valhalla strongly prefers roads with a bike lane. Without them, a road like Commonwealth Avenue looks like any busy road, and bike routes avoid it. | Most of the 12 bike differences | Nothing. A separate cycleway is a segment of its own and is not affected. |
| **Walk your bike** (OSM `bicycle=dismount`) | Valhalla lets bikes use such paths at walking speed. The conversion drops the tag, so the path is left to the default for its class, which for footways is no bikes. One test trip went 6.6 km around a 30 m path. | 766 ways | Nothing. Mapping it to `allowed` would let bikes ride at full speed where signs say to walk. |
| **Ferry crossing times** (OSM `duration`) | Valhalla uses a default ferry speed instead of the timetable. | A walking trip took a different harbor ferry | Nothing. |
| **Hazardous loads and axle load** (OSM `hazmat`, `hazmat:*`, `maxaxleload`) | Valhalla's truck routes can avoid roads closed to hazardous loads, such as tunnels, and roads with an axle-load limit. The schema has no hazmat mode, and limits axle count, not load. | Massachusetts, by `valhalla_build_statistics`: OSM's build closes 139 km to hazardous loads, 116 of them motorway, and has 68 edges with an axle-load limit. Ours has none. | Nothing. |
| **How rough a track is** (OSM `tracktype`) | Valhalla drives a track at 20 km/h for grade 1 down to 10 for grade 4, and 5 without a grade. | Zurich: 92% of its 12,800 tracks have a grade, most often grade 2 (15 km/h). With 5 km/h, 32 car trips there took much longer detours than on OSM, some over twice as long. | Drives every track at 15 km/h. That matched 23 more car trips in Zurich, and 3 fewer in Nairobi, where most tracks have no grade. Across Massachusetts, 5 of the 6 car and truck trips that took less time on Overture start or end on a track without a grade, which OSM's build drives at 2 km/h once it is slowed for dirt. |

## Lost when converting from OSM

The schema could say these, but Overture's conversion from OSM loses them. The first three have
been reported to Overture; the last two haven't yet.

| What happens | What routes lose | Seen | What this build does |
|---|---|---|---|
| **Access rules come out in the wrong order** for "last matching rule wins". For example, `oneway=yes` with `hgv=destination` becomes `denied: backward` followed by `allowed: hgv at_destination`. | Read as the schema says, trucks and bikes may go the wrong way down one-way streets, and trucks may go under low bridges. | Massachusetts: 11,284 segments open to trucks against one-way traffic, 296 to trucks over a size limit | A rule with a heading or a size limit outranks a general `allowed`. See [findings](findings.md#overture-data). |
| **Separate size limits are merged into one rule.** `maxheight=8'0"` with `maxlength=24'0"` becomes `denied` when height is over 8 ft *and* length is over 24 ft. | Read as the schema says, a vehicle that is only too tall, or only too long, may pass. | Massachusetts: 56 segments, nearly all on the Merritt Parkway, and 6 rules pairing weight with height or length | Applies each condition as its own limit. With this, Valhalla's statistics count 179 edges with a length limit, against 106 before and 193 in OSM's build. |
| **One-way for everyone, people on foot included.** `oneway=yes` becomes `denied: backward` with no mode. | Nobody may walk against the traffic. | Nearly every one-way street | Lets people on foot walk both ways, unless a rule names them. |
| **`oneway:bicycle=no` is dropped**, so streets that are two-way for bikes are one-way. | Contraflow bike lanes, a quick way through many neighborhoods. | Marshall Street, Beacon Street, Columbus Avenue and others | Nothing: the data doesn't say. |
| **One-way that OSM only implies is dropped.** `junction=roundabout`, `junction=circular` and `highway=motorway` are one-way in OSM unless tagged otherwise, but only an explicit `oneway` tag is converted. | Cars may go round those roundabouts the wrong way. These roundabouts also aren't found [below](#inferred-roundabouts), because the loop isn't one-way. | 51 roundabout segments in Boston; 2 of 725 motorway segments | Nothing yet. |
| **Private roads read as open to all.** `access=private` becomes a single rule, `allowed` when `recognized: as_private`, with nothing denying anyone else. | Read literally, a private road is a public one. | About 4,200 such rules in Boston | Treats such a road as open only to trips that start or end on it, as Valhalla does with OSM. |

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
roads join. It doesn't follow driveways, parking aisles or link roads, so circular drives and
highway junctions aren't taken for roundabouts. Set `infer_roundabouts = false` to turn this off.

In Boston, 94% of the segments it marks are roundabouts in OSM, and most of the rest are traffic
circles that OSM doesn't tag, such as Oak Square. It finds 81% of OSM's roundabout segments. Most
of the ones it misses are among the 51 that the conversion leaves two-way (see above). Marking
roundabouts made three more car and truck trips match OSM. Two others changed: one goes round a
roundabout the conversion left two-way, and the other is a near tie.
