# Roadmap

Show how well Overture supports routing today and make the gaps visible to consumers
and data producers. A trip can succeed because the converter worked around a missing
attribute or ambiguous rule. Track both the trip and the interpretation so a future
schema or data fix can be verified. The project provides tools and evidence for people
running their own builds. Hosting a routing service is outside its scope.

## Routing and data quality

- [x] Make geometric roundabout detection opt-in and record the setting in comparisons.
- [x] Report [selected interpretations](input.md#consumer-interpretations) by segment and
  reason alongside route results, including counts that stay the same across releases.
- [x] Check [access rule order and coverage](input.md#source-access-checks) on each
  release, independently of route results.
- [x] Separate source ingestion from build coordination, check mode constants across
  languages and run Rust formatting and Clippy in CI.
- [x] Check [admin coverage](input.md#country-coverage), handle empty area selections
  and record [native assignments and time zone provenance](runbook.md#time-zones).
- [x] Run [known-answer and timed trips](cases.md#compare-the-source-and-the-tiles)
  on each candidate release and retain the rules and interpretations for those roads.
- [x] Check [other themes for roundabout and access evidence](theme-evidence.md).
- [ ] Retire workarounds once [published rules and affected trips](routing-evidence.md#when-to-remove-an-interpretation)
  agree. Repeat the [stock and corrected sign controls](routing-evidence.md#stop-signs-at-tile-boundaries)
  on each new Valhalla version.
- [ ] When an explicit roundabout attribute is available, compare it with the inferred
  loops and check directions and travel times before retiring the detector.

## Single-machine builds

**Keep native tile construction on one host.** The [Texas measurements](large-areas.md#native-construction-on-texas)
show how thread count affects build time and peak memory. For larger areas, size
local scratch and memory first. Conversion can still use independent workers when
a cluster is already available.

## Milestone progress

| Order | Milestone | Where we are | Decision or next deliverable |
|---|---|---|---|
| 1 | [Route attribution](#1-verify-route-attribution) | Complete · [comparison and results](routing-evidence.md#route-segment-attribution) | Keep the diagnostic opt-in |
| 2 | [Parquet and provenance](#2-keep-source-information-with-each-way) | Complete · [worker contract](worker.md) | Keep the sorted map optional |
| 3 | [Portable conversion](#3-package-one-conversion-worker) | Complete · [one wheel](worker-wheels.md) | Keep one set of conversion rules in Rust |
| 4 | [Distributed assembly](#4-move-only-the-tables-each-stage-needs) | Complete · [storage trial](storage-trial.md) | Split assembly when the writer runs elsewhere |
| 5 | [Larger builds](#5-measure-the-whole-build) | [Hosted comparison](large-areas.md#when-to-use-separate-workers) and [Texas trial](large-areas.md#native-construction-on-texas) | Size one builder before a worldwide trial |

Checked items below are completed work, including experiments. See [what works today](#what-works-today)
for the features available in the normal installation.

### 1. Verify route attribution

- [x] Compare the segment sequences obtained from Protobuf way IDs and from retracing
  the same shape on [400 London trips](../checks/trips/london.csv).
- [x] Add a comparison command for one trip or a trip CSV. Verify the build ID for both
  paths, show the first differing edge and separate endpoint differences from those
  inside the route. Start with `london-auto-6` and `london-bicycle-47`.
- [x] Turn explained cases into small fixtures with known expected paths. Cover partial
  edges, repeated roads and multiple legs. Distinguish a way's span on its source
  segment from the portion a trip actually traversed.
- [x] Test direct attribution on [each supported Valhalla version](runbook.md#valhalla-compatibility).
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
- [x] Specify the prepared and converted schemas, partition and ID assignment, ordering
  and receipt checks. Record format version, routing rules and producer versions separately.
  Reject incompatible results and test retries in different completion orders.
- [x] Carry source, segment ID and start and end fractions on each way. Update the writer,
  rejected-rule diagnostics and lookup clients together. Check identical results with
  local and remote reads before making the sorted map an optional export.

### 3. Package one conversion worker

- [x] [Compare Rust and Python](large-areas.md#comparing-python-and-rust-workers) on London
  and Massachusetts, including typed rows, memory, build time and 800 trips.
- [x] [Test three Overture releases and two Linux architectures](large-areas.md#packaged-worker-trial).
  Check connector placement, repeated coordinates, close rule boundaries, Unicode route numbers and cross-part turns.
  Compare compressed bytes as well as speed and peak memory.
- [x] Run an installed worker from the CLI and Python without Rust on the search path.
- [x] Offer Rust on the [CLI](runbook.md#conversion-worker), in Python and on
  Spark executors. Check mixed retries, compatible wheels and Unicode route labels.
- [x] Package the CLI, Python API and Rust worker together. Compare regional routes
  and diagnostics with the Python converter and retire the duplicate implementation.

### 4. Move only the tables each stage needs

Today, conversion can run on several machines. Preparation, turn and sign resolution
and native tile construction each run on a single host.

- [x] [Retry individual parts](runbook.md#retry-individual-parts), verify immutable results
  in an [object store](objects.md) and send only task and result references through
  [PySpark](objects.md#use-an-existing-spark-cluster).
- [x] [Resolve cross-part turns and signs](large-areas.md#inputs-to-the-resolver)
  from a small subset of worker output in a local trial.
- [x] Give local and distributed callers the [same Python operations](objects.md#use-the-same-stages-locally-and-on-workers)
  for preparing a plan, converting a part and assembling verified results. Let the scheduler
  handle retries. Check receipts before fetching worker tables and stage each file once.
- [x] Let the resolver read only the required tables and let the [writer host](objects.md#use-a-separate-writer-host) fetch
  verified road parts directly. Check coverage, diagnostics and routes against a local
  build, including a [retried part at a tile boundary](../tests/test_resolution.py).
- [x] Measure bytes transferred, duplicate uploads, retry costs and cleanup on a [live store](storage-trial.md).

### 5. Measure the whole build

- [x] [Compare one host with three GitHub-hosted workers](large-areas.md#when-to-use-separate-workers)
  including startup, queueing and transfers.
- [x] Extend the [hosted benchmark](../checks/benchmark_parts.py) through native tile
  construction and compare fixed trips. Track preparation, part sizes, retries,
  transfers, assembly, native memory and scratch disk.
- [x] [Time native stages separately](large-areas.md#streaming-native-input) and
  pass sorted way nodes to the native writer in typed batches.
- [x] [Compare typed and text transfer](large-areas.md#which-tables-benefit-from-typed-transfer)
  across all seven input tables. Keep typed transfer focused on way nodes.
- [x] [Measure a larger region](large-areas.md#native-construction-on-texas) with
  several thread counts, including local scratch and route checks.
- [ ] Budget peak memory and scratch space before a worldwide trial. Keep regional
  validation runnable on GitHub-hosted runners.

A warm-cluster comparison and distributed joins can wait until input preparation
or conversion limits a real workload.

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
