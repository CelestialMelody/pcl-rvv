# PCL RVV LiDAR E2E

本目录为 GroundCluster 和 ScanOdometry 提供可重复的主机测试、QEMU correctness（正确性）、板卡
correctness、结果查看和目标板 benchmark（性能测试）流程。
默认流程使用仓库内确定性合成 fixture（夹具）；真实 SemanticKITTI 是独立的可选数据流程，属于未来工作。

配置交叉工具链、QEMU、PCL profiles 和可选板卡连接信息见[配置说明](doc/configuration.zh.md)。逐步运行全部功能见
[E2E 运行指南](doc/runbook.zh.md)。两个应用各运行了什么、correctness 与 benchmark 的区别见
[测试程序说明](doc/test-programs.zh.md)；当前有哪些数据、如何生成见[数据源说明](doc/data-sources.zh.md)。

## 快速开始

从仓库根目录检查环境并运行共享 Python 合同测试：

```bash
make -C test-rvv/e2e --no-print-directory help
make -C test-rvv/e2e --no-print-directory check_python_deps
make -C test-rvv/e2e --no-print-directory check_config
make -C test-rvv/e2e --no-print-directory test_python
```

运行一次 GroundCluster 合成数据 QEMU correctness。每次运行使用新的应用构建目录：

```bash
RUN_ROOT="$PWD/tmp/e2e/runs/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -p "$RUN_ROOT"
make -C test-rvv/e2e --no-print-directory qemu_smoke \
  APP_ID=lidar_ground_cluster APP_BUILD_ROOT="$RUN_ROOT/ground"
```

说明：`test_cpp` 只适用于 GroundCluster 的 C++ 合同。ScanOdometry 的完整应用 correctness 使用下面的
`qemu_smoke`，其 app-local Python 测试命令见[运行指南](doc/runbook.zh.md)。

## 主机测试与 QEMU

```bash
make -C test-rvv/e2e --no-print-directory test_python
make -C test-rvv/e2e --no-print-directory test_cpp APP_ID=lidar_ground_cluster
make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=lidar_ground_cluster \
  APP_BUILD_ROOT=<new-absolute-app-build-root>
make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry \
  EXPERIMENT=apps/scan_odometry/config/experiments/provided-standard.yaml \
  APP_BUILD_ROOT=<new-absolute-app-build-root>
make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry \
  EXPERIMENT=apps/scan_odometry/config/experiments/pcl-icp-standard.yaml \
  APP_BUILD_ROOT=<new-absolute-app-build-root>
```

每次 QEMU correctness 都必须使用此前不存在的 `APP_BUILD_ROOT`。构建只读取现有
`PROFILE_BUILD_ROOT/{baseline,rvv}/install`，不隐式重建 PCL；应用侧目录存在时失败，不复用旧 binary。
QEMU 只支持 correctness、日志形状和实际运行路径检查，不用于性能结论。

## 板卡正确性

创建新应用构建、部署并运行：

```bash
make -C test-rvv/e2e --no-print-directory board_run_fresh \
  APP_ID=lidar_ground_cluster APP_BUILD_ROOT=<new-absolute-app-build-root> \
  BOARD_COLLECTION_ID=<new-collection-id>
```

将占位符替换为尚未使用的绝对构建路径和 collection ID。`provided`、`pcl_icp` 的完整板卡步骤见运行指南。

ScanOdometry 需分别选择对应实验：

```bash
make -C test-rvv/e2e --no-print-directory board_run_fresh \
  APP_ID=scan_odometry BOARD_EXPERIMENT=apps/scan_odometry/config/experiments/provided-standard.yaml \
  APP_BUILD_ROOT=<new-absolute-app-build-root> BOARD_COLLECTION_ID=<new-collection-id>
make -C test-rvv/e2e --no-print-directory board_run_fresh \
  APP_ID=scan_odometry BOARD_EXPERIMENT=apps/scan_odometry/config/experiments/pcl-icp-standard.yaml \
  APP_BUILD_ROOT=<new-absolute-app-build-root> BOARD_COLLECTION_ID=<new-collection-id>
```

`board_run_fresh` 从本轮新 binary 解析并复制动态库、loader 和 SONAME 名称；quick runner 产生运行状态与
每帧 stdout/stderr，主机 comparator 生成 `correctness-report.jsonl`。本轮 GroundCluster、ScanOdometry
`provided`、`pcl_icp` 三组板卡 correctness 均已通过（分别 5/5、3/3、3/3 帧）。
执行、抓回、解析或业务比较任一失败都会使命令失败。
`board_run` 只复用调用者给出的准确远端部署路径和对应本地部署目录。

每次重跑必须使用新的 `APP_BUILD_ROOT` 和 `BOARD_COLLECTION_ID`。同一个 collection ID 还会占用
`build/board-deploy/`、`log/board-workflow/`、`log/board/` 以及板卡远端 deployment；只删除其中一个目录
不足以解除覆盖保护。失败 run 的精确清理和 `board-deploy` 的创建时机见[运行指南的失败重跑章节](doc/runbook.zh.md#板卡失败重跑与精确清理)。

## 查看正确性结果

`board_result` 从应用和 collection ID 推导
`log/board/<app_id>/<collection-id>/<collection-id>-correctness/correctness-report.jsonl`，
逐帧显示 `[PASS]`/`[FAIL]`、失败的比较项及通过数；有失败时命令返回非零。它只读取报告，不重新运行板卡。

```bash
make -C test-rvv/e2e --no-print-directory board_result \
  APP_ID=<app_id> BOARD_COLLECTION_ID=<collection-id>
```

也可直接读取任意报告：`python3 test-rvv/e2e/scripts/show_board_result.py <correctness-report.jsonl>`。
JSONL（每行一条 JSON）中的每行对应一帧，包含 baseline/RVV 退出状态、执行/解析/业务比较结果和具体比较项；
本命令是它的终端摘要，不另造一套正确性判断。

## 查看显式 RVV 的板卡测量

先确保指定部署已有全部通过的板卡正确性报告，并在当前 shell 配好板卡 SSH 代理。
`board_benchmark` 复用该部署中的原二进制与输入，不重建或部署 PCL/应用；默认在同一 CPU 上每侧预热 3 次，
做 10 对交替的 baseline/RVV 运行，并立即显示每帧中位数、比值与配对范围：

```bash
make -C test-rvv/e2e --no-print-directory board_benchmark \
  APP_ID=<app_id> BOARD_DEPLOYMENT_ID=<passed-correctness-deployment-id>
```

自动生成的新 benchmark ID 决定本地报告目录 `log/board/<app_id>/<benchmark-id>/`，其中有 `report.txt`、
`summary.json`、每次运行的 stdout/stderr 和状态表；远端只在现有部署的 `output/<benchmark-id>/` 新增目录。
比值为 `median(baseline_ms) / median(RVV_ms)`，大于 1 表示本帧 RVV 较快。
两侧均启用 Eigen RVV 和编译器自动向量化；RVV 侧额外在 PCL 库和应用模板编译中启用 `__RVV10__`，
所以这是显式 RVV 构建开关的增量对比，不是纯标量对 RVV，也不能仅靠计时定位到某个 helper。
当前三组测量与解释见[板卡测量与证据边界](doc/benchmark.zh.md)；correctness 与 benchmark 在
执行次数和交替顺序上的差异见[测试程序说明](doc/test-programs.zh.md)。

复用已有部署时，同时提供准确远端路径与匹配的本地部署根：

```bash
make -C test-rvv/e2e --no-print-directory board_run \
  APP_ID=lidar_ground_cluster \
  BOARD_EXISTING_DEPLOYMENT_PATH=<exact-existing-deployment-path> \
  BOARD_EXISTING_DEPLOYMENT_ROOT=<matching-local-deployment-root> \
  BOARD_COLLECTION_ID=<new-collection-id>
```

## 产物布局

```text
PROFILE_BUILD_ROOT/<baseline|rvv>/install/
APP_BUILD_ROOT/<app-id>/<baseline|rvv>/objects/
APP_BUILD_ROOT/<app-id>/<baseline|rvv>/app/<binary>
<deployment>/bin/{baseline,candidate}/<binary>
<deployment>/lib/{baseline,candidate}/<runtime libraries>
<deployment>/{data,args,order.tsv,correctness-thresholds.yaml,deployment-files.list}
```

build、profile、log、manifest 和 collection 均不作为当前运行输入；当前命令对准确输出路径拒绝覆盖。
当前验证路径和证据边界见两个应用的 evaluation。

## 文档

- [测试程序说明](doc/test-programs.zh.md)
- [数据源说明](doc/data-sources.zh.md)
- [当前 harness 架构](doc/harness-architecture.zh.md)
- [合同与字段参考](doc/harness-contract-reference.zh.md)
- [配置](doc/configuration.zh.md)
- [测试](doc/testing.zh.md)
- [当前状态](doc/results.zh.md)
- [E2E 运行指南](doc/runbook.zh.md)
- [逐步运行记录](doc/run-commands.md)
- [GroundCluster evaluation](apps/lidar_ground_cluster/doc/lidar_ground_cluster-evaluation.zh.md)
- [ScanOdometry evaluation](apps/scan_odometry/doc/scan_odometry-evaluation.zh.md)
