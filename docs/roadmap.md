# Roadmap

Build a routing graph on one machine, trace a trip back to its source roads and explain
what changed between two builds. Larger jobs should be able to run the same conversion
on an existing cluster. Local builds need neither Spark nor a cloud account.

**First, verify which roads a route used.** On a [London replay](routing-evidence.md#route-segment-attribution),
the two methods we tested identified different source segments on 41 of 400 trips.
We want to understand those differences before changing how we store or retrieve the IDs.

## Milestone progress

| Order | Milestone | Where we are | Next deliverable |
|---|---|---|---|
| 1 | [Route attribution](#1-verify-route-attribution) | Compared two ways to identify roads on Valhalla 3.9.3 | A repeatable comparison on the same tiles |
| 2 | [Parquet and provenance](#2-keep-source-information-with-each-way) | Tested source columns on the ways themselves | A versioned, private worker contract and compatibility tests |
| 3 | [Portable conversion](#3-package-one-conversion-worker) | Measured a standalone Rust prototype | Packaged worker trials against the Python reference |
| 4 | [Distributed assembly](#4-move-only-the-tables-each-stage-needs) | Local retries, object storage and a PySpark example work | Resolve turns and signs without copying all road geometry |
| 5 | [Larger builds](#5-measure-the-whole-build) | Regional benchmarks on one host and separate runners | Measure an existing cluster against one host, including transfers |

Checked items below are completed work, including experiments. See [what works today](#what-works-today)
for the features available in the normal installation.

### 1. Verify route attribution

- [x] Compare the segment sequences obtained from Protobuf way IDs and from retracing
  the same shape on [400 London trips](../checks/trips/london.csv).
- [ ] Add a comparison command for one trip or a trip CSV. Verify the build ID for both
  paths, show the first differing edge and separate endpoint differences from those
  inside the route. Start with `london-auto-6` and `london-bicycle-47`.
- [ ] Turn explained cases into small fixtures with known expected paths. Cover partial
  edges, repeated roads and multiple legs. Distinguish a way's span on its source
  segment from the portion a trip actually traversed.
- [ ] Test direct attribution on [each supported Valhalla version](runbook.md#valhalla-compatibility).
  Compare accuracy, request count and latency before choosing a default. Keep JSON
  routing and directions without segment lookup available.

### 2. Keep source information with each way

The unit of conversion is one prepared Parquet part. A worker reads that part and its
plan, writes compressed Parquet tables and returns a receipt identifying the results.
It needs no neighboring parts, scheduler or Valhalla installation.

- [x] [Compare joining and splitting ways](routing-evidence.md#way-boundaries). Keep compatible
  pieces of one source segment together and preserve junction nodes.
- [x] [Test storing source fields on ways](large-areas.md#source-columns-on-ways) and
  recover the existing mapping by selecting those columns.
- [ ] Specify the prepared and converted schemas, partition and ID assignment, ordering
  and receipt checks. Record format version, routing rules and producer versions separately.
  Reject incompatible results and test retries in different completion orders.
- [ ] Carry source, segment ID and start and end fractions on each way. Update the writer,
  rejected-rule diagnostics and lookup clients together. Check identical results with
  local and remote reads before making the sorted map an optional export.

### 3. Package one conversion worker

- [x] [Compare Rust and Python](large-areas.md#comparing-python-and-rust-workers) on London
  and Massachusetts, including typed rows, memory, build time and 800 trips.
- [ ] Extend the comparison to more releases and architectures. Check connector placement,
  repeated coordinates, close rule boundaries, Unicode route numbers and cross-part turns.
  Compare compressed bytes as well as speed and peak memory.
- [ ] Try prebuilt workers from the CLI and Python without a local Rust toolchain.
  Switch only if the packaged worker preserves routing and diagnostics and the measured
  benefit holds. Keep one maintained implementation of the conversion rules.

### 4. Move only the tables each stage needs

Today, conversion can run on several machines. Preparation, turn and sign resolution
and native tile construction each run on a single host.

- [x] [Retry individual parts](runbook.md#retry-individual-parts), verify immutable results
  in an [object store](objects.md) and send only task and result references through
  [PySpark](objects.md#use-an-existing-spark-cluster).
- [x] [Resolve cross-part turns and signs](large-areas.md#inputs-to-the-resolver)
  from a small subset of worker output in a local trial.
- [ ] Give local and distributed callers the same Python operations for preparing a plan,
  converting a part and assembling verified results. Let the scheduler handle retries.
- [ ] Let the resolver read only the required tables and let the native writer fetch
  verified road parts directly. Check coverage, diagnostics and routes against a local
  build, including a [retried part at a tile boundary](../tests/test_boundaries.py).
- [ ] Measure bytes transferred, duplicate uploads, retry costs and cleanup on a live store.

### 5. Measure the whole build

- [x] [Compare one host with three GitHub-hosted workers](large-areas.md#when-to-use-separate-workers)
  including startup, queueing and transfers.
- [ ] Compare a larger extract on one host and an existing cluster. Track preparation,
  uneven part sizes, assembly, native memory and scratch disk through to routable tiles.
- [ ] If preparation limits scale, test distributed joins against the same partition plan
  and connector IDs. Budget separately for single-host native construction before a
  worldwide trial. Keep regional validation runnable on GitHub-hosted runners.

## What works today

- [Build and route locally](../README.md#try-it), [add roads or closures](input.md),
  and inspect source IDs and road properties in the [route explorer](explore.md).
- [Compare configurations](compare.md), [investigate a changed route](compare.md#investigate-a-changed-route)
  and [try a street closure](closure-demo.md). The [monthly check](findings.md#release-check)
  compares 2,000 fixed trips across five cities. [Known-answer cases](cases.md) check
  expected behavior on specific roads.
- [Verify cached inputs](input.md#reusing-a-download), [replay tile builds](runbook.md#check-tile-reproducibility),
  [read a remote way map](input.md#reading-a-remote-way-map) and
  [test a candidate before switching](runbook.md#test-a-candidate-and-roll-back).
  See the [attribution guide](licenses.md) for sharing routes and tiles.

## Longer-term work

- Join new roads between existing connectors while keeping grade-separated crossings apart.
- Explore [extension fields](https://github.com/OvertureMaps/schema/pull/655), local-language
  names and country-specific access defaults.
- Investigate matching roads after geometry edits and reusing unaffected tiles across builds.
- Work with upstream projects on a versioned input to Valhalla's `constructedges` stage
  and support for external source IDs in route responses.
