# What works and what doesn't yet

For anyone deciding whether to use this. Unless it says otherwise, figures are from Overture release
2026-11-18.0. The details are in [gaps.md](gaps.md) and [findings.md](findings.md).

## In short

- **You get** a working, unmodified Valhalla on open Overture data, on your own data in the same schema, or both. It
  routes cars, trucks, buses, bikes and people on foot, and says which Overture segments a route uses.
- **In five cities, about 19 of 20 car trips raised no flag** in a comparison with Valhalla built
  from OpenStreetMap (OSM). The table below explains what the check measured.
- **On long trips the difference is larger.** The main reason is one Overture flag that marks open roads as
  under construction.
- **Bikes do worst**, because Overture has no field for painted bike lanes and gives too little about surfaces.
- It is a prototype. Someone has to run it, and nobody offers support.
- **If you publish routes or tiles,** the data's license asks for a credit and more: [licenses](licenses.md).

## Comparing trips

We asked both builds for the same 400 trips in each area. The table counts trips that passed
the original comparison. Travel time could differ by up to 10% or one minute, whichever was
larger. Distance could differ by up to 10% or half a kilometer, whichever was larger.
That comparison also counted trips with no route on either build. It did not test which streets
the routes followed. [Current reports](findings.md#release-check) separate these measurements.

| Trips with no flag | Car, of 200 | Truck, of 60 | Walking, of 70 | Bike, of 70 | All |
|---|---|---|---|---|---|
| Massachusetts, up to 200 km | 194 | 57 | 68 | 67 | 97% |
| São Paulo | 194 | 57 | 69 | 63 | 96% |
| Boston | 194 | 56 | 69 | 59 | 95% |
| Nairobi | 186 | 52 | 70 | 68 | 94% |
| London | 188 | 55 | 70 | 60 | 93% |
| Zurich | 185 | 54 | 67 | 54 | 90% |
| Luxembourg¹ | 173 | 49 | 68 | 57 | 87% |

¹ Release 2026-12-16.0, against OSM of 2026-12-21. We looked at 26 of the car and truck trips that differ. 12 use a
farm or forest track, which the two builds drive at different speeds. 7 more go through a neighboring country, where the
OSM file for Luxembourg has no roads.

**On long trips,** the count is stricter: a trip differs if over 5% of the time or of the way does.

| | Trips | Differ | Main reason |
|---|---|---|---|
| Lower 48 states, all kinds | 720 | 204 | Open roads marked as under construction: 106 |
| Germany, car and truck | 168 | 71 | The same: 35 |
| Germany, bike | 75 | 58 | Surface: 29 |
| Germany, walking | 50 | 6 | Not traced |

In travel time the two are closer than that: across the lower 48, 707 of the 720 trips take within 10% of the time on OSM.

## What works

| | |
|---|---|
| **Who may use a road** | Cars, trucks, buses, bikes and people on foot, private roads, closures at certain times |
| **Turns** | Forbidden turns, except those below |
| **Trucks** | Limits on height, width, length and weight |
| **Speeds** | Limits, also for trucks and for times of day |
| **Directions** | Street names, route numbers, signs and exit numbers, countries and states |
| **Signals, stop signs and gates** | From Overture's points |
| **Your own data** | New roads, or changes to Overture's, such as a closure. [How](input.md) |
| **Any country or box** | One script fetches it. The largest we built is the lower 48 states |

## What doesn't work yet

Most of these are missing or wrong in the data, so any router that reads Overture has them.

| What you may see | Who feels it | How often | What helps |
|---|---|---|---|
| **A detour around an open motorway**, because a flag says it is under construction ([gap 3](gaps.md#3-open-roads-are-marked-under-construction)) | Car and truck on long trips | Main cause in 106 of 552 such trips in the lower 48 | Valhalla's `ignore_construction` in `costing_options` |
| **No way onto an island by car.** Overture doesn't say which ferries take cars, so we take none ([gap 1](gaps.md#1-car-ferries-are-closed-to-cars)) | Cars and trucks | Wherever a ferry is the only way | `cars_on_ferries = true` in the config opens all ferries |
| **A turn that is forbidden at rush hour** ([gap 4](gaps.md#4-timed-turn-bans-are-dropped)) | All vehicles | 548 turns in Massachusetts | – |
| **A turn that a sign forbids, or no way through where one is allowed** ([gap 49](gaps.md#49-the-one-turn-a-sign-allows-gets-banned)) | All vehicles | 9,580 turns worldwide | – |
| **A bike route on a rougher or busier road**: no painted bike lanes, and fine gravel looks like coarse gravel ([gaps 20](gaps.md#20-painted-bike-lanes) and [23](gaps.md#23-bare-ground-becomes-unpaved)) | Bikes | Main cause in 37 of 75 long bike trips in Germany | – |
| **A detour for bikes around a one-way street** that they may use both ways ([gap 11](gaps.md#11-contraflow-for-bikes-is-dropped)) | Bikes | 5,267 km in Germany | – |
| **A route down a farm road that is closed to you** ([gap 42](gaps.md#42-farm-only-roads-are-open-to-everyone)) | Car and bike | 70,000 km in Germany | – |
| **A winter road in summer** ([gap 51](gaps.md#51-winter-roads-are-open-all-year)) | All | 73,489 km, mostly in Russia and Canada | – |
| **Tolls**: "avoid tolls" does nothing ([gap 18](gaps.md#18-tolls)) | Car and truck | Every toll road | – |
| **No lane guidance** ([gaps 26](gaps.md#26-lane-counts) and [34](gaps.md#34-turn-lanes)) | Drivers | Always | – |

[gaps.md](gaps.md) has all 60, with sizes and examples.

## Before you rely on it

- **Try your own area first.** Make a few trips you know, and use
  [the comparison](../README.md#compare-with-osm) where we have trips.
- **Machine:** a small country runs on a laptop. For Germany plan on 4 cores, 18 GB of memory and an hour, and for the lower
  48 states on three hours and 100 GB of disk. [What it took](large-areas.md).
- **New data:** each new release means a new build. There are no updates in between, and no live traffic.
- **Valhalla's version matters.** We [test releases 3.9.0 through 3.9.3](runbook.md#valhalla-compatibility).
  Keep the writer and service on the same release. The layout of intermediate files can change.
- **No whole-world build** has been tried.
