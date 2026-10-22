# ScanOdometry: Application-Level RVV Evidence and Reproduction Report

## Current Status

The current shared application identifier is `app_id=scan_odometry`, with two formal modes:
`provided` and `pcl_icp`. This round used fresh, independent application build roots, reused the
existing baseline/RVV PCL installs, and produced three evidence layers:

| Evidence | `provided` | `pcl_icp` |
| --- | --- | --- |
| QEMU correctness | 3/3 passed | 3/3 passed |
| Board correctness | 3/3 passed | 3/3 passed |
| Board paired measurement (full-application median ratios) | 0.965–1.032x, all MIXED | 1.003–1.037x, all MIXED |

Both QEMU summaries report `evidence_role=qemu_correctness`, and every frame has
`correctness_pass=true`. Board reports are under
`log/board/<app_id>/<collection-id>/<collection-id>-correctness/` and contain run status,
stdout/stderr, and the host comparator report; the directory name comes from each run's
`BOARD_COLLECTION_ID`, and these are git-ignored local run artifacts that are not distributed with the
release tree. Both modes reused the existing baseline/RVV PCL installs and did not rebuild PCL.

Result fingerprint/checksum and the result fingerprint in the shared `CommonFrameEnvelope` are
removed. Input source SHA, actual PCD/TSV SHA checks, canonical pair identity, strict JSONL parsing,
frame/side pairing, and the app comparator remain. QEMU and single-run board correctness timing are
not performance results.

Therefore:

    performance_conclusion_allowed = false
    decision_bucket = null

## Abstract

ScanOdometry consumes point-cloud frame pairs and estimates the rigid transform between the two
frames. It has two distinct algorithm paths: `provided` uses an externally supplied correspondence
table plus a single SVD solve, while `pcl_icp` uses PCL correspondence search and iterates to
convergence (2–3 rounds in practice). Both share input gating, the covariance-rank degeneracy check,
the SVD rigid solve, and residual validation.

All three evidence layers reused the existing PCL installs:

- both modes passed QEMU and board correctness on 3 synthetic frame pairs each;
- one bounded board paired measurement ran on each mode's correctness-passing deployment;
- the measurement shows near-1x full-application ratios with mixed per-frame direction, while the
  **registration components** show a larger difference.

## 1. Background and Objectives

### 1.1 Application Background

ScanOdometry processes a frame pair: a source cloud, a target cloud, and (in `provided` mode) the
correspondences between them. The application estimates the rigid transform that maps source onto
target and reports rotation error, translation error, and residual. The current input is a
repository-local deterministic synthetic fixture scoped to `pcl::PointXYZ`, `Scalar=float`, and dense
xyz AoS, with a minimum of 16 eligible correspondences. See
[Data sources](../../../doc/data-sources.zh.md) for the data layout.

### 1.2 Current Evidence Scope

1. Baseline/RVV applications are compiled from explicit PCL installs into independent fresh app roots.
2. Each mode completed app-local Python contracts, QEMU correctness, and board correctness on 3
   synthetic frame pairs.
3. Each mode completed one bounded board paired measurement on its correctness-passing deployment.
4. Application correctness, collection completion, and performance permission are kept separate.

No PCL production source was changed in this scope, and diagnostic evidence was not promoted to
production adoption.

## 2. System Design

### 2.1 Input, Configuration, and Output Contract

The application descriptor is [app.yaml](../app.yaml):

| Item | Definition |
| --- | --- |
| Application ID | scan_odometry |
| Binary | scan_odometry |
| Modes | provided, pcl_icp |
| Point type | pcl::PointXYZ |
| Scalar | float |
| Layout | dense xyz AoS |
| Experiments | config/experiments/provided-standard.yaml, pcl-icp-standard.yaml |
| PCL modules | 2d, common, features, filters, kdtree, octree, registration, sample_consensus, search |

The application output contains frame pair identity, `mode`, `result_status`,
`correspondence_count`, `iteration_count`, `converged`, `estimated_pose`, error fields, residual, and
timing fields. At startup the application recomputes the byte SHA-256 of the source/target PCD and the
provided TSV and compares them with the expected values passed on the command line.

### 2.2 The Two Algorithm Paths

`provided` (`runProvided` in [src/pipeline.cpp](../src/pipeline.cpp)):

    TSV row validation -> build PCL correspondences -> source/target covariance-rank check
      -> one TransformationEstimationSVD solve -> transformPointCloud -> residual check

`pcl_icp` (`runPclIcp` in the same file):

    initial pose transform -> loop (at most 30 iterations):
      CorrespondenceEstimation nearest-neighbour search (distance threshold 3.0)
      -> correspondence validation -> covariance-rank check -> SVD incremental solve
      -> accumulate pose -> residual -> convergence criteria (translation/rotation/fitness)
    return on convergence; otherwise continue; report max_iterations_reached when exhausted

Both share `covarianceRank` (degeneracy check), `rigidTransformIsValid`, and the fail-closed
validation in `buildProvidedCorrespondences` / `validateSearchCorrespondences`.

### 2.3 Current Build and Deployment

Baseline and RVV use the same ISA, ABI, dependency root, and PCL module set. The principal difference is:

- baseline: pcl_explicit_rvv=false;
- RVV: pcl_explicit_rvv=true.

## 3. `provided` vs `pcl_icp`, and Why the Results Differ

This is the point that most needs to be stated clearly. The two modes are **not two repetitions of
the same experiment**; they are two different algorithm entry points.

| | `provided` | `pcl_icp` |
| --- | --- | --- |
| Correspondence source | externally supplied TSV file | PCL `CorrespondenceEstimation` search |
| Nearest-neighbour search | no | yes, re-run every iteration |
| Iteration | no, one SVD solve | yes, at most 30 rounds with convergence criteria |
| Extra input requirement | `--correspondence-tsv` and `--correspondence-sha256` | none; supplying them is an error |
| Observed `iteration_count` | 0 | 2–3 |
| `search_call_attempted` | false | true |
| Dominant cost | `rigid_svd_ms` (application-side template) | `correspondence_build_ms` (PCL shared-library search) |

There are three sources of difference:

1. **Different correspondences.** `provided` uses a precomputed TSV with a fixed row count (20 rows
   for the `correct` case, 16 for `dropout`); `pcl_icp` re-searches every round, so point pairs are
   determined by the distance threshold. For the same case the two may select different pairs, and the
   estimated poses are therefore not bitwise identical.
2. **Different iteration counts.** `pcl_icp` iterates to convergence, re-searching and accumulating an
   incremental pose each round, so it makes more PCL calls; `provided` solves once.
3. **Different cost structure.** `provided`'s dominant cost is the application-side template-
   instantiated SVD; `pcl_icp`'s dominant cost is search inside the PCL shared library. The same RVV
   build switch acts on two different things, so the benefit naturally differs.

The two modes deliberately reuse the same source/target PCD bytes, differing only in
`sequence_index`, `frame_pair_id`, and identity hashes, precisely so that the difference comes from
the algorithm path rather than the input.

**Therefore the component ratios of the two modes must not be compared with each other, nor with the
full-application ratio.** They measure different things. The `provided` registration-component ratio
(about 1.29–1.34x) is clearly higher than `pcl_icp`'s (about 1.08–1.09x), which is consistent with
`provided`'s cost sitting in an application-compiled template path while `pcl_icp`'s cost sits more in
search and orchestration. With no profile or assembly attribution evidence, however, this remains an
explanatory hypothesis.

## 4. Test Design and Execution

### 4.1 Host and App-Local Python Contracts

    make -C test-rvv/e2e --no-print-directory test_python
    python3 -m unittest discover \
      -s test-rvv/e2e/apps/scan_odometry/tests/python -p 'test_*.py'

The shared suite covers configuration parsing, deployment preparation and execution, JSONL parsing,
business comparison, timeout/exit propagation, and no-overwrite publication. The app-local suite
covers the config contract, manifest and generator, output support, output contract, adapter
contract, and provided TSV handling.

### 4.2 QEMU Correctness

Each mode uses a previously unused application build root:

```bash
make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry \
  EXPERIMENT=apps/scan_odometry/config/experiments/provided-standard.yaml \
  APP_BUILD_ROOT=<new-absolute-app-build-root>
make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry \
  EXPERIMENT=apps/scan_odometry/config/experiments/pcl-icp-standard.yaml \
  APP_BUILD_ROOT=<new-absolute-app-build-root>
```

Each mode runs only 3 frame pairs because the experiment declares
`evidence.qemu_cases: [correct, dropout, planar-non-collinear]`, and the runner keeps only frames with
matching `case_tags`. Of the 12 frame pairs, `provided` takes `pair-000000`, `pair-000002`, and
`pair-000003`; `pcl_icp` takes `pair-000006`, `pair-000008`, and `pair-000009`.

### 4.3 Board Correctness

`board_run_fresh` compiled both sides with a new `APP_BUILD_ROOT` and `BOARD_COLLECTION_ID`, deployed,
executed baseline/RVV frame by frame, and had the host adapter comparator produce
`correctness-report.jsonl`. Both modes report `execution_pass`, `parse_pass`, and `correctness_pass`
true for all 3 frame pairs, with no failed gates.

This proves the current application identity runs correctly on the target board and exercises the
deployment, fetch, and comparison chain. It provides no performance information.

### 4.4 Relationship to the Benchmark

Correctness and `board_benchmark` run the same binaries and the same argument files; they differ only
in repetition count, alternation order, and post-hoc statistics. The correctness report is a hard
precondition for the benchmark. The difference list is in
[Test programs](../../../doc/test-programs.zh.md#4-correctness-与-benchmark-的区别).

## 5. Analysis

### 5.1 Correctness

| Layer | `provided` | `pcl_icp` |
| --- | --- | --- |
| App-local Python contracts | passed | passed |
| QEMU correctness | 3/3 | 3/3 |
| Board correctness | 3/3 | 3/3 |

The conclusion covers the current application identity, the current 3 synthetic frame pairs, and the
current execution path only. The `outlier`, `collinear`, and `coincident` cases are outside the
current correctness scope (filtered out by `qemu_cases`), as are SemanticKITTI, other point types,
other Scalar types, and other layouts.

### 5.2 Board Measurement

The benchmark reused this round's correctness-passing deployments, with three warmups and ten
alternating pairs per frame per mode.

Full-application `full_e2e_ms`:

| Mode | Per-frame median ratios | Pair range | Direction |
| --- | --- | --- | --- |
| `provided` | 1.032x / 0.965x / 1.000x | 0.867–1.186x | 3/3 MIXED |
| `pcl_icp` | 1.003x / 1.037x / 1.028x | 0.940–1.080x | 3/3 MIXED |

Component median ratios (baseline / RVV):

| Mode | `registration_total_ms` | `pcl_call_ms` |
| --- | --- | --- |
| `provided` | 1.29–1.34x | 1.24–1.29x |
| `pcl_icp` | 1.08–1.09x | 1.03–1.09x |

The ratio is `median(baseline) / median(RVV)`; greater than 1 means RVV was faster for that frame.

**How to read this:**

- All three `pcl_icp` frame medians exceed 1 (1.003–1.037x), yet the pair ranges still cross 1x, so
  the direction is labelled MIXED. A median above 1 and a consistent direction are different things;
  the latter requires **all** ten paired ratios to point the same way.
- The full-application ratios are near 1x because registration accounts for only 0.07–0.26 ms of a
  roughly 1.4 ms full measurement; the rest is input decoding, orchestration, and serialization.
- Component ratios are not full-application gains and must not be added to `full_e2e_ms`: they are two
  different partitions of the same time span.
- The two modes' component ratios must not be compared with each other, for the reasons in section 3.

The raw `report.txt`, `summary.json`, and JSONL stay in each run's own
`log/board/<app_id>/<benchmark-id>/` directory; they are local run artifacts and are not distributed
with the release tree.

### 5.3 Main-Cost Dilution Hypothesis

The full timing boundary includes PCD file reads and decoding, TSV parsing, pipeline compute, pose
error calculation, and JSONL serialization. Registration is only a small part of it. No profile or
assembly attribution currently identifies the timing difference with a specific RVV helper, so
dilution of local vectorization gains by input/output and orchestration remains a hypothesis.

Each cloud here has only 20 points and each frame pair only 16–20 correspondences. That scale by
itself suppresses any visible per-point vectorization benefit and lets fixed overhead dominate the
timing. This too needs profile evidence before it can be confirmed.

### 5.4 Conclusion Boundary

- One collection, ten pairs per frame per mode, rerun budget 0, decision bucket `descriptive_only`;
- it describes only the build-switch difference on these 6 synthetic frame pairs;
- it does not generalize to real scans, other point counts, point types, layouts, row sources, or
  hardware;
- no performance conclusion follows from QEMU or correctness results;
- registration-component differences do not imply full-application acceleration, nor do they show
  that RVV is ineffective.

## 6. Traceability Map

| Object | Layer | Role | Evidence role | Location |
| --- | --- | --- | --- | --- |
| main | application public entry | mode parsing, input identity checks, serialization | application entry contract | [src/main.cpp](../src/main.cpp) |
| runProvided | provided pipeline | TSV validation, covariance rank, one SVD, residual | provided full boundary | [src/pipeline.cpp](../src/pipeline.cpp) |
| runPclIcp | pcl_icp pipeline | search, iteration, convergence criteria, pose accumulation | pcl_icp full boundary | [src/pipeline.cpp](../src/pipeline.cpp) |
| buildProvidedCorrespondences | correspondence | fail-closed TSV row validation and PCL construction | input contract | [src/correspondence.cpp](../src/correspondence.cpp) |
| validateSearchCorrespondences | correspondence | fail-closed search-result validation | search contract | [src/correspondence.cpp](../src/correspondence.cpp) |
| runtime_adapter.py | shared ABI | parsing, identity conversion, business comparator | shared ABI contract | [runtime_adapter.py](../runtime_adapter.py) |
| tests/python | app-local tests | config, manifest, generator, output contract | correctness contract | [test_provided_tsv.py](../tests/python/test_provided_tsv.py) |
| qemu_smoke | QEMU runner | 3-frame correctness per mode | QEMU correctness only | [Makefile](../../../Makefile) |
| board_run_fresh | board runner | build, deploy, execute, fetch, compare | board correctness | [board.mk](../../../board.mk) |
| board_benchmark | board measurement | warmups plus alternating paired measurement | one descriptive measurement | [scripts/board_benchmark.py](../../../scripts/board_benchmark.py) |

## 7. Conclusion and Next Work

1. Both modes' input identity, correspondence, pose estimation, and JSONL correctness contracts are
   supported by the current test chain.
2. QEMU and target-board comparator correctness passed 3/3 in each mode.
3. One bounded paired board measurement shows near-1x full-application ratios with mixed per-frame
   direction; it establishes neither stable acceleration nor a negative result.
4. Registration-component ratios exceed 1 in both modes, but a component view is not a
   full-application gain, and the two modes are not comparable with each other.
5. This report does not support presenting scan_odometry as a stable RVV acceleration example.

Next work:

- profile or assembly attribution is needed to locate the component difference in a specific helper
  and to test the dilution hypothesis;
- bringing `outlier`, `collinear`, and `coincident` into the correctness scope requires extending
  `evidence.qemu_cases` and re-collecting the full evidence chain;
- real-data claims require lawful data preparation and independent validation first;
- any new board run must use a new app build root and collection ID.

## 8. Reproduction Commands and Evidence Boundary

    make -C test-rvv/e2e --no-print-directory check_config
    make -C test-rvv/e2e --no-print-directory test_python
    make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry EXPERIMENT=apps/scan_odometry/config/experiments/provided-standard.yaml APP_BUILD_ROOT=<new-root>
    make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry EXPERIMENT=apps/scan_odometry/config/experiments/pcl-icp-standard.yaml APP_BUILD_ROOT=<new-root>
    make -C test-rvv/e2e --no-print-directory board_run_fresh APP_ID=scan_odometry BOARD_EXPERIMENT=apps/scan_odometry/config/experiments/provided-standard.yaml APP_BUILD_ROOT=<new-root> BOARD_COLLECTION_ID=<new-id>
    make -C test-rvv/e2e --no-print-directory board_run_fresh APP_ID=scan_odometry BOARD_EXPERIMENT=apps/scan_odometry/config/experiments/pcl-icp-standard.yaml APP_BUILD_ROOT=<new-root> BOARD_COLLECTION_ID=<new-id>
    make -C test-rvv/e2e --no-print-directory board_benchmark APP_ID=scan_odometry BOARD_DEPLOYMENT_ID=<passed-id>

Build directories, board output, and private local configuration are not documentation evidence paths;
they are git-ignored local run artifacts.
