# E2E 运行指南

本指南说明如何从本机环境检查开始，运行主机测试、QEMU correctness（正确性）、板卡 correctness、结果查看和目标板 benchmark（性能测试）：

- GroundCluster synthetic-smoke：5 帧。
- ScanOdometry `provided`：3 帧。
- ScanOdometry `pcl_icp`：3 帧。

correctness 流程比较 baseline 与 RVV 的业务输出和正确性 gate（验收条件）。报告中的
`baseline` 关闭 PCL 显式 RVV、`candidate` 开启它；两侧都保留 Eigen RVV 和编译器自动向量化，
所以 baseline 不是纯标量。单次正确性运行不会把计时字段解释为性能收益。

各命令实际运行了什么、correctness 与 benchmark 的程序差异见[测试程序说明](test-programs.zh.md)；
当前输入数据有哪些、如何生成见[数据源说明](data-sources.zh.md)。

## 1. 环境检查

在仓库根目录执行：

```bash
cd /path/to/pcl
make -C test-rvv/e2e --no-print-directory help
make -C test-rvv/e2e --no-print-directory check_python_deps
make -C test-rvv/e2e --no-print-directory check_config
```

按[配置说明](configuration.zh.md)准备交叉工具链、QEMU 和现有 baseline/RVV PCL install。板卡用户、地址和远端路径
放在被忽略的 `config.mk` 或当前 shell 环境中；板卡目标会执行 SSH preflight（预检），无需把连接信息写入命令示例。

## 2. 主机 Python 合同测试

```bash
make -C test-rvv/e2e --no-print-directory test_python
python3 -m unittest discover \
  -s test-rvv/e2e/apps/scan_odometry/tests/python \
  -p 'test_*.py'
```

这一步验证共享 runner/configuration、adapter、JSONL、comparator（比较器）、失败传播和 ScanOdometry 本地 Python 合同，不运行 QEMU 或板卡。

release hygiene（发布卫生）检查是可选的本地文档与发布候选审计：

```bash
make -C test-rvv/e2e --no-print-directory check_release
```

## 3. GroundCluster C++ 合同

此目标会在 QEMU 下运行 GroundCluster C++ 合同：

```bash
make -C test-rvv/e2e --no-print-directory test_cpp APP_ID=lidar_ground_cluster
```

`test_cpp` 当前是 GroundCluster 专用目标；传入 `APP_ID=scan_odometry` 会被 Makefile 拒绝。ScanOdometry 仓库中有
`tests/test_icp.cpp`、`tests/test_output_contract.cpp` 和 `tests/test_pipeline.cpp` 三个 C++ 测试源文件，
但当前没有接入公共 `test_cpp` 构建目标。ScanOdometry 的公开运行验证使用 app-local Python 测试和下面的
`qemu_smoke` baseline/RVV 应用 correctness；这些 C++ 源文件不会被 `qemu_smoke` 自动编译。

## 4. QEMU Correctness

每组必须使用此前不存在的应用构建根。三个构建根互相独立，但都复用已有 baseline/RVV PCL install。

```bash
RUN_ROOT="$PWD/tmp/e2e/runs/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -p "$RUN_ROOT"

make -C test-rvv/e2e --no-print-directory qemu_smoke \
  APP_ID=lidar_ground_cluster \
  APP_BUILD_ROOT="$RUN_ROOT/app-ground" \
  QEMU_SUMMARY="$RUN_ROOT/qemu-ground.json"

make -C test-rvv/e2e --no-print-directory qemu_smoke \
  APP_ID=scan_odometry \
  EXPERIMENT=apps/scan_odometry/config/experiments/provided-standard.yaml \
  APP_BUILD_ROOT="$RUN_ROOT/app-scan-provided" \
  QEMU_SUMMARY="$RUN_ROOT/qemu-scan-provided.json"

make -C test-rvv/e2e --no-print-directory qemu_smoke \
  APP_ID=scan_odometry \
  EXPERIMENT=apps/scan_odometry/config/experiments/pcl-icp-standard.yaml \
  APP_BUILD_ROOT="$RUN_ROOT/app-scan-pcl-icp" \
  QEMU_SUMMARY="$RUN_ROOT/qemu-scan-pcl-icp.json"
```

每组 QEMU 会实际编译 baseline/std 和 RVV 两个应用 binary，然后逐帧运行并调用应用 comparator。
成功摘要中应看到 `evidence_role=qemu_correctness`，并且 Ground 为 5/5、两个 Scan mode 各为 3/3。

查看 QEMU 的逐帧 std/RVV 对比摘要：

```bash
python3 - "$RUN_ROOT/qemu-ground.json" "$RUN_ROOT/qemu-scan-provided.json" "$RUN_ROOT/qemu-scan-pcl-icp.json" <<'PY'
import json
import sys
from pathlib import Path

for argument in sys.argv[1:]:
    summary = json.loads(Path(argument).read_text(encoding="utf-8"))
    print(f"app={summary['app_id']} role={summary['evidence_role']}")
    for row in summary["correctness"]:
        comparison = row.get("comparison") or {}
        failed = [gate["name"] for gate in comparison.get("gates", [])
                  if gate.get("pass") is not True]
        print(
            f"  frame={row['frame_id']} "
            f"std_run={comparison.get('baseline_run_id', '-')} "
            f"rvv_run={comparison.get('candidate_run_id', '-')} "
            f"correctness={row['correctness_pass']} "
            f"failed_gates={','.join(failed) or '-'}"
        )
PY
```

## 5. 板卡 Correctness

以下命令会新建应用构建目录、部署 runtime tree、运行板卡 quick runner、抓回日志并生成主机比较报告。

```bash
RUN_ROOT="$PWD/tmp/e2e/board-runs/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -p "$RUN_ROOT"

RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"
GROUND_ID="ground-$RUN_ID"
make -C test-rvv/e2e --no-print-directory board_run_fresh \
  APP_ID=lidar_ground_cluster \
  APP_BUILD_ROOT="$RUN_ROOT/ground" \
  BOARD_COLLECTION_ID="$GROUND_ID"

PROVIDED_ID="scan-provided-$RUN_ID"
make -C test-rvv/e2e --no-print-directory board_run_fresh \
  APP_ID=scan_odometry \
  BOARD_EXPERIMENT=apps/scan_odometry/config/experiments/provided-standard.yaml \
  APP_BUILD_ROOT="$RUN_ROOT/scan-provided" \
  BOARD_COLLECTION_ID="$PROVIDED_ID"

ICP_ID="scan-icp-$RUN_ID"
make -C test-rvv/e2e --no-print-directory board_run_fresh \
  APP_ID=scan_odometry \
  BOARD_EXPERIMENT=apps/scan_odometry/config/experiments/pcl-icp-standard.yaml \
  APP_BUILD_ROOT="$RUN_ROOT/scan-pcl-icp" \
  BOARD_COLLECTION_ID="$ICP_ID"
```

不要复用已有 `APP_BUILD_ROOT`、`BOARD_COLLECTION_ID` 或 deployment 目录。应用构建只读取已有 PCL install，
不会隐式重建 PCL。

### 板卡失败重跑与精确清理

`board_run_fresh` 的顺序是：先在 `APP_BUILD_ROOT` 编译 baseline/RVV 应用，再由
`prepare_board_deploy` 创建本地 `build/board-deploy/<app_id>/<collection-id>/`，然后写入
`log/board-workflow/<app_id>/<collection-id>/deploy.log` 并部署到板卡。部署树不是在
`make` 启动时创建的，而是在应用编译成功后、SSH 部署前创建的。部署树中包含应用 binary、动态库、输入数据、
参数和 quick runner。

同一个 `BOARD_COLLECTION_ID` 同时决定以下路径：

```text
test-rvv/e2e/build/board-deploy/<app_id>/<collection-id>/
test-rvv/e2e/log/board-workflow/<app_id>/<collection-id>/
test-rvv/e2e/log/board/<app_id>/<collection-id>/
<PCL_RVV_BOARD_REMOTE_PATH>/<app_id>/<collection-id>/
```

这些路径都采用禁止覆盖策略。因此只删除 `build/board-deploy` 后重跑仍可能因为已有
`board-workflow/.../deploy.log`、本地结果或远端 deployment 而失败。推荐为每次重跑生成新的 ID：

```bash
E2E_ROOT="$PWD/test-rvv/e2e"
RUN_ID="ground-$(date -u +%Y%m%dT%H%M%SZ)-$$"
RUN_ROOT="$PWD/tmp/e2e/runs/board-$RUN_ID"
mkdir -p "$RUN_ROOT"

make -C "$E2E_ROOT" --no-print-directory board_run_fresh \
  APP_ID=lidar_ground_cluster \
  APP_BUILD_ROOT="$RUN_ROOT/app" \
  BOARD_COLLECTION_ID="$RUN_ID"
```

如果必须重用一个已经失败的 ID，先只读确认该 ID 没有远端 deployment，再按失败命令中使用的准确路径清理。
下面示例只清理一个失败的 GroundCluster run；把三个变量替换为实际值，不要改成整个 `build/` 或 `log/`：

```bash
E2E_ROOT="$PWD/test-rvv/e2e"
APP_ID="<app-id>"
BOARD_COLLECTION_ID="<failed-collection-id>"
APP_BUILD_ROOT="<the-APP_BUILD_ROOT-used-by-that-failed-run>"
REMOTE_ROOT="${PCL_RVV_BOARD_REMOTE_PATH:?set PCL_RVV_BOARD_REMOTE_PATH first}"

ssh -o BatchMode=yes \
  "$PCL_RVV_BOARD_USER@$PCL_RVV_BOARD_HOST" \
  "if [ -e '$REMOTE_ROOT/$APP_ID/$BOARD_COLLECTION_ID' ]; then \
     printf '%s\\n' 'remote deployment exists; stop and inspect it: ' \
       '$REMOTE_ROOT/$APP_ID/$BOARD_COLLECTION_ID'; exit 2; \
   fi"

rm -rf -- "$E2E_ROOT/build/board-deploy/$APP_ID/$BOARD_COLLECTION_ID"
rm -rf -- "$E2E_ROOT/log/board-workflow/$APP_ID/$BOARD_COLLECTION_ID"
rm -rf -- "$E2E_ROOT/log/board/$APP_ID/$BOARD_COLLECTION_ID"
rm -rf -- "$APP_BUILD_ROOT"
```

远端 deployment 存在时不要执行上面的本地清理后继续重跑；先报告准确远端路径并使用新的
`BOARD_COLLECTION_ID`。`make -C test-rvv/e2e clean` 只清可再生的构建/日志（保留 `build/profiles` 与 `log/board`）；
需要连 PCL profiles 与板卡证据一起清时用 `make -C test-rvv/e2e clean-profiles`。两者都不是
普通失败重跑的默认动作。

## 6. 查看结果与运行 Benchmark

板卡报告位于：

```text
test-rvv/e2e/log/board/<app_id>/<collection-id>/<collection-id>-correctness/correctness-report.jsonl
```

每行对应一帧。用一个 Make 命令按应用与 collection ID 自动定位报告，显示逐帧 `[PASS]`/`[FAIL]`：

```bash
make -C test-rvv/e2e --no-print-directory board_result \
  APP_ID=lidar_ground_cluster BOARD_COLLECTION_ID="$GROUND_ID"
make -C test-rvv/e2e --no-print-directory board_result \
  APP_ID=scan_odometry BOARD_COLLECTION_ID="$PROVIDED_ID"
make -C test-rvv/e2e --no-print-directory board_result \
  APP_ID=scan_odometry BOARD_COLLECTION_ID="$ICP_ID"
```

需要查看两侧原始 JSONL 时，使用报告中的 `baseline.stdout_path` 和 `candidate.stdout_path`，它们相对于同一
collection correctness 目录。例如：

```bash
REPORT_ROOT="test-rvv/e2e/log/board/<app_id>/<collection-id>/<collection-id>-correctness"
cat "$REPORT_ROOT/runs/<baseline-run-id>/stdout.jsonl"
cat "$REPORT_ROOT/runs/<candidate-run-id>/stdout.jsonl"
```

这里的 baseline/RVV 对比是 correctness comparator：会比较身份、阶段结果、质量 gate、pose/cluster 等应用业务字段。
它不是性能对比。要观察目标板上的显式 RVV 构建开关差异，复用已通过的部署运行
以下命令。benchmark 只在目标板执行，不改变当前部署：

```bash
make -C test-rvv/e2e --no-print-directory board_benchmark \
  APP_ID=lidar_ground_cluster BOARD_DEPLOYMENT_ID="$GROUND_ID"
make -C test-rvv/e2e --no-print-directory board_benchmark \
  APP_ID=scan_odometry BOARD_DEPLOYMENT_ID="$PROVIDED_ID"
make -C test-rvv/e2e --no-print-directory board_benchmark \
  APP_ID=scan_odometry BOARD_DEPLOYMENT_ID="$ICP_ID"
```

当前范围和局限见[板卡测量说明](benchmark.zh.md)。

## 7. 可选数据和重跑说明

- [数据源说明](data-sources.zh.md)介绍合成数据、人工 SemanticKITTI 格式夹具和真实数据准备/校验命令。真实数据不属于默认流程。
- 常规应用运行复用已有 baseline/RVV PCL install。`qemu_smoke` 和 `board_run_fresh` 不会自动重建 PCL。
- 同一 ID 对应唯一输出路径。重跑使用新的 `APP_BUILD_ROOT`、`BOARD_COLLECTION_ID` 和 `RUN_ROOT`，不要移动或重命名已有 collection。
- 清理分三档，按「重跑时会冲突的东西」划分：

  | Target | 删除 | 保留 |
  | --- | --- | --- |
  | `clean` | `build/riscv`、`build/quality-presence-contract.jsonl`、`log/qemu`、`log/board-workflow` | PCL profiles、板卡证据、`tmp/e2e` |
  | `clean-runs` | `build/apps`、`build/board-deploy`、`tmp/e2e/runs`、`log/board`、`log/board-workflow` | **`build/profiles`** |
  | `clean-profiles` | `build/profiles`、`log/board` | 其余全部 |

  三者都不触碰板卡远端目录。`clean-runs` 是「重放整份运行指南」的那一档：它删掉应用构建树、
  本地部署树、本地 collection 与运行目录，于是同一组 `APP_BUILD_ROOT` / `BOARD_COLLECTION_ID`
  可以再次使用；`DRY_RUN=1` 只预览。PCL profile 不删，因为它要二十多分钟重建。

- **板卡远端部署要单独清**。`board_run_fresh` 要求远端路径不存在，所以同一 id 重跑前执行：

  ```bash
  make -C test-rvv/e2e board_clean APP_ID=<app> BOARD_COLLECTION_ID=<id> DRY_RUN=1  # 预览
  make -C test-rvv/e2e board_clean APP_ID=<app> BOARD_COLLECTION_ID=<id>
  ```

  它只删 `<PCL_RVV_BOARD_REMOTE_PATH>/<APP_ID>/<BOARD_COLLECTION_ID>`，路径不是该根的绝对
  子目录时直接拒绝。也可以换一个新的 `BOARD_COLLECTION_ID`，效果相同。

### 从源码构建 PCL profiles

只有一个入口，路径全部来自 `config.mk`（`PCL_SRC_DIR`、`RV_INSTALL_DIR`、`CROSS_COMPILE`，
输出目录 `PROFILE_BUILD_ROOT` 默认 `build/profiles`）：

```bash
make -C test-rvv/e2e build_pcl
```

它按 `PROFILE_NAMES`（默认 `baseline rvv`）逐个执行 `build-pcl`，并先跑
`validate_build_profiles`。已有 profile 目录不会被覆盖——需要重建时换一个根目录：

```bash
make -C test-rvv/e2e build_pcl PROFILE_BUILD_ROOT="$PWD/tmp/e2e/pcl-profiles/$(date -u +%Y%m%dT%H%M%SZ)"
```

之后应用构建和板卡命令要传 `PROFILE_BUILD_ROOT="<该根>"`；建在默认位置时无需额外参数。

需要 `cmake` 与 `ninja`；缺任何一个都会以 `[FAIL]` 加具体命令名退出。`build_baseline` 和
`build_rvv` 构建的是应用，不是 profile。

## 8. 正确性通过条件

完整 correctness 复跑的通过条件：

- GroundCluster：5 条报告均为 `execution_pass=true`、`parse_pass=true`、`correctness_pass=true`。
- ScanOdometry `provided`：3 条报告全部通过。
- ScanOdometry `pcl_icp`：3 条报告全部通过。
- 每条报告的 `baseline` 与 `candidate` 均为退出码 0，且 `failed_gates=-`。

当前 collection ID 只用于定位本轮结果，不作为新运行 ID。QEMU 时间不用于性能结论；性能判断仅依据目标板测量及其明确的证据边界。
