# PCL RVV LiDAR E2E

[中文说明](README.zh.md)

This directory provides repeatable host tests, QEMU correctness, target-board correctness, report viewing, and
target-board measurements for GroundCluster and ScanOdometry (`provided` and `pcl_icp`). The default workflows
use deterministic synthetic fixtures. Real SemanticKITTI data is an optional, separate workflow and remains
future work.

Configure the cross toolchain, QEMU, and existing baseline/RVV PCL installs using the
[configuration guide](doc/configuration.zh.md). For the full command sequence, see the
[E2E runbook in Chinese](doc/runbook.zh.md). For what each test program does and how correctness
differs from benchmark, see [Test programs](doc/test-programs.zh.md) (Chinese); for what data exists and
how it is generated, see [Data sources](doc/data-sources.zh.md) (Chinese).

## Quick Start

From the repository root, check the local environment and run the shared contract suite:

```bash
make -C test-rvv/e2e --no-print-directory help
make -C test-rvv/e2e --no-print-directory check_python_deps
make -C test-rvv/e2e --no-print-directory check_config
make -C test-rvv/e2e --no-print-directory test_python
```

Run one GroundCluster synthetic QEMU correctness check. Use a new application build root for every run:

```bash
RUN_ROOT="$PWD/tmp/e2e/runs/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -p "$RUN_ROOT"
make -C test-rvv/e2e --no-print-directory qemu_smoke \
  APP_ID=lidar_ground_cluster APP_BUILD_ROOT="$RUN_ROOT/ground"
```

## Board Workflows

Create and run a fresh board correctness collection with a unique collection ID:

```bash
make -C test-rvv/e2e --no-print-directory board_run_fresh \
  APP_ID=lidar_ground_cluster APP_BUILD_ROOT=<new-absolute-app-build-root> \
  BOARD_COLLECTION_ID=<unique-collection-id>
```

Replace the placeholders with an unused absolute build path and collection ID. See the runbook for the complete
ScanOdometry board workflows.

Read an existing collection or measure an existing passing deployment:

```bash
make -C test-rvv/e2e --no-print-directory board_result \
  APP_ID=<app-id> BOARD_COLLECTION_ID=<collection-id>
make -C test-rvv/e2e --no-print-directory board_benchmark \
  APP_ID=<app-id> BOARD_DEPLOYMENT_ID=<passing-deployment-id>
```

`board_benchmark` runs on the target board. It reports one bounded paired measurement and does not establish
stable performance by itself. See the [measurement scope and current results](doc/benchmark.zh.md).

## Documentation

- [Test programs](doc/test-programs.zh.md)
- [Data sources](doc/data-sources.zh.md)
- [Complete E2E runbook (Chinese)](doc/runbook.zh.md)
- [Step-by-step run commands (Chinese)](doc/run-commands.md)
- [Harness architecture](doc/harness-architecture.zh.md)
- [Harness contracts](doc/harness-contract-reference.zh.md)
- [Configuration](doc/configuration.zh.md)
- [Testing](doc/testing.zh.md)
- [Current results and limitations](doc/results.zh.md)
- [GroundCluster evaluation](apps/lidar_ground_cluster/doc/lidar_ground_cluster-evaluation.en.md)
- [ScanOdometry evaluation](apps/scan_odometry/doc/scan_odometry-evaluation.en.md)
