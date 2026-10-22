# LiDAR Ground Cluster: Application-Level RVV Evidence and Reproduction Report

## Current Status

The current shared application identifier is `app_id=lidar_ground_cluster`. This round used a fresh
application build directory, reused the existing baseline/RVV PCL installs, and produced three
evidence layers:

| Evidence | Scope | Result |
| --- | --- | --- |
| QEMU correctness | 5 synthetic-smoke frames | baseline/RVV comparator 5/5 passed |
| Board correctness | the same 5 frames, fresh deployment | execution, parsing, and business comparison all passed |
| Board paired measurement | the same deployment, 10 pairs per frame | full-application median ratios 1.001–1.013x, all MIXED |

The QEMU summary is produced by this round and records `evidence_role=qemu_correctness` together with
the exact binary paths on both sides. Board reports are under
`log/board/<app_id>/<collection-id>/<collection-id>-correctness/`, whose name comes from this run's
`BOARD_COLLECTION_ID`; they are git-ignored local run artifacts and are not distributed with the
release tree.

Result fingerprint/checksum, layered build identity, deployment-manifest replay, and file-SHA
attestation are not current contracts. Input source SHA, strict JSONL parsing, the GroundCluster
comparator, runtime dependency/loader/SONAME deployment, and failure propagation remain. The QEMU and
original board workflows produce correctness evidence only.

Therefore:

    performance_conclusion_allowed = false
    decision_bucket = null

Neither QEMU nor board correctness supports a performance conclusion. The board paired measurement is
one round of descriptive data and cannot be promoted to a stable speedup. This evaluation is not a
production doc-rvv closeout and does not claim acceleration in a production entry point.

## Abstract

GroundCluster is a PointXYZI point-cloud application for ground segmentation and obstacle clustering.
It removes non-finite points, crops an ROI, runs VoxelGrid downsampling, estimates a plane with
fixed-parameter RANSAC, removes ground points, and extracts obstacle clusters with a KdTree and
Euclidean clustering. The business output retains source-point identity, voxel provenance, ground
masks, cluster members, correctness fields, and timing; result fingerprint/checksum was removed.

All three evidence layers reused the existing PCL installs and did not rebuild PCL:

- QEMU correctness passed 5/5 on the five synthetic-smoke frames, with both binaries compiled under
  this round's fresh application root;
- board correctness executed baseline/RVV on the same five frames and passed the host comparator;
- the board paired measurement shows full-application ratios near 1x with mixed per-frame direction.

## 1. Background and Objectives

### 1.1 Application Background

GroundCluster is organized as an auditable pipeline: input adaptation, cleanup, spatial cropping,
voxel downsampling, ground-model estimation, ground removal, obstacle clustering, canonicalization,
and JSONL serialization. It includes a synthetic PCD adapter and a SemanticKITTI adapter. Real
SemanticKITTI is future work; repository SemanticKITTI files serve adapter contract and one small
fixture only, as described in [Data sources](../../../doc/data-sources.zh.md).

### 1.2 Current Evidence Scope

1. Baseline/RVV applications are compiled from explicit PCL installs into independent fresh app roots.
2. C++ contracts, QEMU correctness, and board correctness ran on the five-frame synthetic-smoke input.
3. One bounded board paired measurement ran on the same deployments that passed correctness.
4. Application correctness, collection completion, and performance permission are kept separate.

No PCL production source or GroundCluster business algorithm was changed in this scope, and diagnostic
evidence was not promoted to production adoption.

## 2. System Design

### 2.1 Input, Configuration, and Output Contract

The application descriptor is [app.yaml](../app.yaml):

| Item | Definition |
| --- | --- |
| Application ID | lidar_ground_cluster |
| Binary | lidar_ground_cluster |
| Adapters | synthetic_pcd; SemanticKITTI implemented but not run on real data |
| Point type | pcl::PointXYZI |
| Experiment | config/experiments/synthetic-smoke.yaml |
| PCL modules | 2d, common, features, filters, geometry, kdtree, ml, octree, sample_consensus, search, segmentation |

required_pcl_modules is a dependency-closure subset of the shared module set. The application link
command uses only that declared closure and does not force unrelated PCL libraries into the binary.

The output contract contains pipeline status and structured errors, point counts for each stage,
plane coefficients, ground masks, voxel provenance, cluster members, and timing fields. Result
fingerprint/checksum fields were removed.

### 2.2 Processing Pipeline

    PCD/SemanticKITTI adapter
      -> frame identity and source-point IDs
      -> finite-point cleanup
      -> ROI crop
      -> PCL VoxelGrid
      -> voxel provenance reconstruction
      -> PCL plane SAC/RANSAC
      -> ground mask and ground removal
      -> PCL KdTree Euclidean clustering
      -> canonical ordering
      -> truth evaluation / JSONL serialization

The experiment freezes ROI [-20,20] x [-20,20] x [-3,8], VoxelGrid leaf size 0.2, plane/RANSAC,
seed policy pcl_fixed_12345, 100 SAC iterations, cluster tolerance 0.5, and cluster size range
[3,10000]. Every stage retains source-point identity, so the comparator can verify which input point
each output point came from.

### 2.3 Current Build and Deployment

Baseline and RVV use the same ISA, ABI, dependency root, and PCL module set. The principal difference is:

- baseline: pcl_explicit_rvv=false;
- RVV: pcl_explicit_rvv=true.

`build_baseline/build_rvv` compile the application against explicit baseline/RVV PCL installs and
require new app-side build directories. Deployment resolves the actual runtime dependencies from the
exact binary and copies libraries, SONAME names, and the loader. It does not create or replay
build/deployment identity manifests.

## 3. Implementation

### 3.1 Application Entry and Argument Contract

[src/main.cpp](../src/main.cpp) owns the argument allowlist, numeric parsing, truth-capability
parsing, adapter selection, pipeline invocation, and JSONL serialization. The current formal runner
uses correctness timing mode only.

### 3.2 Pipeline Implementation

[src/pipeline.cpp](../src/pipeline.cpp) implements LidarPipeline::run: input validation, finite
cleanup, ROI crop, PCL VoxelGrid, provenance reconstruction, PCL SAC plane segmentation, ground
masking, ground removal, PCL Euclidean clustering, canonical sorting, and timing.

### 3.3 Correctness and Identity Protection

[tests/test_pipeline.cpp](../tests/test_pipeline.cpp) covers source identity, truth capability,
adapter contracts, the SemanticKITTI fixture, Voxel provenance, duplicate coordinates, stable
ordering, fixed SAC seed, empty input, invalid configuration, JSONL timing boundaries, truth
projection, source IDs, and empty-subset serialization.

## 4. Test Design and Execution

### 4.1 Host and C++ Contracts

    make -C test-rvv/e2e --no-print-directory check_config
    make -C test-rvv/e2e --no-print-directory test_python
    make -C test-rvv/e2e --no-print-directory test_cpp APP_ID=lidar_ground_cluster
    make -C test-rvv/e2e --no-print-directory check_release

test_python validates app/config loading, board runners, JSONL parsing/comparison, exit status,
collection IDs, failure propagation, and no-overwrite publication. test_cpp validates C++ contracts
and runs the test binary in the QEMU environment.

### 4.2 QEMU Correctness

    summary: produced by this round's qemu_smoke; path determined by QEMU_SUMMARY
    evidence_role: qemu_correctness
    frames: 5
    comparator: 5/5 passed
    PCL installs: existing baseline/RVV installs reused

Both exact binary paths are recorded in the summary and were compiled under the fresh app build root.
Output contains no result fingerprint/checksum. QEMU proves result, log shape, and execution path
only; it does not enter a performance conclusion.

### 4.3 Board Correctness

`board_run_fresh` compiled both sides with a new `APP_BUILD_ROOT` and a new `BOARD_COLLECTION_ID`,
assembled the minimal runtime tree, deployed to the board, executed baseline/RVV frame by frame, and
had the host adapter comparator produce `correctness-report.jsonl`. All five frames report
`execution_pass`, `parse_pass`, and `correctness_pass` true, with no failed gates.

This proves the current application identity runs correctly on the target board and exercises the
deployment, fetch, and comparison chain. It provides no performance information.

### 4.4 Relationship to the Benchmark

Correctness and `board_benchmark` run the same binaries and the same argument files; they differ only
in repetition count, alternation order, and post-hoc statistics. The correctness report is a hard
precondition for the benchmark: `board_benchmark` refuses to run unless the report fully passes. The
difference list is in
[Test programs](../../../doc/test-programs.zh.md#4-correctness-与-benchmark-的区别).

## 5. Analysis

### 5.1 Correctness

| Layer | Scope | Result |
| --- | --- | --- |
| Python/C++ contracts | shared suite + GroundCluster C++ tests | passed |
| QEMU correctness | 5 synthetic-smoke frames | 5/5 passed |
| Board correctness | the same 5 frames | 5/5 passed |

The conclusion covers the current application identity, the current synthetic input, and the current
execution path only.

### 5.2 Board Measurement

The benchmark reused this round's correctness-passing deployments, with three warmups and ten
alternating pairs per frame:

| Metric | Per-frame median ratio range | Direction |
| --- | --- | --- |
| `full_e2e_ms` (full application) | 1.001–1.013x | 5/5 frames MIXED |
| `compute_only_ms` (pipeline compute) | 0.997–1.026x | mixed |

The ratio is `median(baseline) / median(RVV)`; greater than 1 means RVV was faster for that frame.
Every frame's ten-pair range crosses 1x, so **these data do not establish stable end-to-end
acceleration**, nor do they show that RVV is ineffective.

Baseline is not purely scalar: both sides retain Eigen RVV and compiler auto-vectorization, while the
RVV side additionally defines `__RVV10__` for PCL and application compilation. This measures the
increment of the explicit RVV build switch.

The raw `report.txt`, `summary.json`, and JSONL stay in that run's own
`log/board/<app_id>/<benchmark-id>/` directory; they are local run artifacts and are not distributed
with the release tree.

### 5.3 Main-Cost Dilution Hypothesis

The full timing boundary includes adapter file reads, pipeline compute, canonicalization, and
serialization. Internally it also includes finite cleanup, ROI filtering, Voxel provenance,
SAC/RANSAC, KdTree clustering, canonical sorting, and JSONL serialization. No profile or assembly
attribution currently identifies the timing difference with one RVV helper, so dilution by the
complete application boundary remains a hypothesis rather than a causal result.

These inputs have only about 220–320 points per frame, with 100 SAC iterations and a cluster size
ceiling of 10000, so a large share of the cost is fixed overhead rather than point-count scaling. That
scale also suppresses any per-point vectorization benefit. This too is a hypothesis that needs
profile evidence.

### 5.4 Conclusion Boundary

- One collection, ten pairs per frame, rerun budget 0, decision bucket `descriptive_only`;
- it describes only the build-switch difference on these five synthetic frames;
- it does not generalize to other point counts, point types, real SemanticKITTI, other row sources,
  other hardware, or isolated PCL kernels;
- no performance conclusion follows from QEMU or correctness results.

## 6. Traceability Map

| Object | Layer | Role | Evidence role | Location |
| --- | --- | --- | --- | --- |
| main | application public entry | arguments, adapter, timing mode, serialization | application entry contract | [src/main.cpp](../src/main.cpp) |
| LidarPipeline::run | application pipeline | cleanup, ROI, VoxelGrid, SAC, ground removal, clustering | full application boundary | [src/pipeline.cpp](../src/pipeline.cpp) |
| PcdAdapter::load | input adapter | synthetic PCD/truth contract | input identity and truth contract | [src/pcd_adapter.cpp](../src/pcd_adapter.cpp) |
| SemanticKittiAdapter::load | input adapter | SemanticKITTI decoding and label mapping | fixture correctness | [src/semantickitti_adapter.cpp](../src/semantickitti_adapter.cpp) |
| test_pipeline.cpp | C++ contract tests | input, truth, provenance, stability, serialization | correctness/fallback contract | [tests/test_pipeline.cpp](../tests/test_pipeline.cpp) |
| qemu_smoke | QEMU runner | five-frame baseline/RVV correctness | QEMU correctness only | [Makefile](../../../Makefile) |
| board_run_fresh | board runner | build, deploy, execute, fetch, compare | board correctness | [board.mk](../../../board.mk) |
| board_benchmark | board measurement | warmups plus alternating paired measurement | one descriptive measurement | [scripts/board_benchmark.py](../../../scripts/board_benchmark.py) |
| build_layers.py build-app | app build | fresh application binary from explicit PCL install | current runtime input | [scripts/build_layers.py](../../../scripts/build_layers.py) |
| generate_evidence_manifest.py prepare-deployment | deployment | binary, runtime dependencies, and inputs | correctness deployment | [scripts/generate_evidence_manifest.py](../../../scripts/generate_evidence_manifest.py) |

## 7. Conclusion and Next Work

1. The application input, pipeline, truth, provenance, and serialization contracts are supported by
   the current test chain.
2. QEMU and target-board comparator correctness both passed 5/5.
3. One bounded paired board measurement shows near-1x full-application ratios with mixed per-frame
   direction; it establishes neither stable acceleration nor a negative result.
4. This report does not support presenting lidar_ground_cluster as a stable RVV acceleration example.

Next work:

- profile or assembly attribution is needed to locate the timing difference in a specific RVV helper
  and to test the dilution hypothesis;
- to extend scale, start from the `standard` (30-frame) or `stress` (100-frame) synthetic profiles and
  re-collect the full evidence chain;
- real SemanticKITTI claims require lawful data preparation and independent validation first;
- any new board run must use a new app build root and collection ID.

## 8. Reproduction Commands and Evidence Boundary

Host contract and QEMU/board correctness commands are in the [E2E README](../../../README.zh.md).
A board fresh run uses a new `APP_BUILD_ROOT` and reuses the existing `PROFILE_BUILD_ROOT`; an existing
app-side profile directory fails, and PCL is never implicitly rebuilt.

    make -C test-rvv/e2e --no-print-directory check_config
    make -C test-rvv/e2e --no-print-directory test_python
    make -C test-rvv/e2e --no-print-directory test_cpp APP_ID=lidar_ground_cluster
    make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=lidar_ground_cluster APP_BUILD_ROOT=<new-root>
    make -C test-rvv/e2e --no-print-directory board_run_fresh APP_ID=lidar_ground_cluster APP_BUILD_ROOT=<new-root> BOARD_COLLECTION_ID=<new-id>
    make -C test-rvv/e2e --no-print-directory board_benchmark APP_ID=lidar_ground_cluster BOARD_DEPLOYMENT_ID=<passed-id>

Build directories, board output, and private local configuration are not documentation evidence paths;
they are git-ignored local run artifacts.
