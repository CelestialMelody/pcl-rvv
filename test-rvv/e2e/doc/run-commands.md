# 运行指南

本文是一份逐步运行记录，按顺序记下环境检查、QEMU、板卡正确性、结果查看和板卡测量的实际命令。
概念说明（各命令运行了什么、correctness 与 benchmark 的区别）见[测试程序说明](test-programs.zh.md)，
数据构成见[数据源说明](data-sources.zh.md)，正式运行指南见[E2E 运行指南](runbook.zh.md)。

文中的 `<pcl-repo-root>`、`<ssh-user>`、`<board-host>`、`<remote-root>`、`<ssh-agent-socket>`
是占位符，按本机情况替换；这些值只应写在被 git 忽略的 `test-rvv/e2e/config.mk` 或当前 shell 环境里，
不要提交。

## 运行

```Shell
cd <pcl-repo-root>          # 例如：克隆仓库的根目录
export SSH_AUTH_SOCK=<ssh-agent-socket>   # 只有用 agent 转发时才需要
export PCL_RVV_BOARD_USER=<ssh-user>
export PCL_RVV_BOARD_HOST=<board-host>
export PCL_RVV_BOARD_REMOTE_PATH=<remote-root>

ip route get "$PCL_RVV_BOARD_HOST"
ssh -o BatchMode=yes \
  -o PasswordAuthentication=no \
  -o KbdInteractiveAuthentication=no \
  -o NumberOfPasswordPrompts=0 \
  -o StrictHostKeyChecking=yes \
  -o ConnectTimeout=10 \
  "$PCL_RVV_BOARD_USER@$PCL_RVV_BOARD_HOST" true
```

- 输出语汇：`[OK]` / `[FAIL]` / `[RUN]` / `[PASS]` 只表达结果或阶段，路径与 JSON 属于
  日志文件；保存下来的运行日志默认可读（`PCL_E2E_OUTPUT_FORMAT=json` 才会输出机器信封）
- `check_config` 检查本机依赖目录、交叉编译器和 QEMU；默认一行结论，加 `V=1` 才打印解析后的路径
- `ip route get` 检查到板卡的路由
- 最后的 SSH 命令检查网络、主机密钥和非交互认证。SSH 成功时通常没有输出，退出码为 0

### QEMU

```Shell
# RUN_QEMU_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"
RUN_QEMU_ID=$(date -u +%Y%m%d)-$$
```

```Shell
RUN_QEMU_ROOT="$PWD/tmp/e2e/runs/qemu/$RUN_QEMU_ID"
mkdir -p "$RUN_QEMU_ROOT"

RUN_QEMU_GROUND_ROOT="$RUN_QEMU_ROOT/ground"
mkdir -p "$RUN_QEMU_GROUND_ROOT"

RUN_QEMU_SCAN_PROVIDED_ROOT="$RUN_QEMU_ROOT/scan-provided"
mkdir -p "$RUN_QEMU_SCAN_PROVIDED_ROOT"

RUN_QEMU_SCAN_ICP_ROOT="$RUN_QEMU_ROOT/scan-icp"
mkdir -p "$RUN_QEMU_SCAN_ICP_ROOT"
```

```Shell
make -C test-rvv/e2e --no-print-directory help

make -C test-rvv/e2e --no-print-directory check_python_deps

make -C test-rvv/e2e --no-print-directory check_config

make -C test-rvv/e2e --no-print-directory test_python

make -C test-rvv/e2e --no-print-directory test_cpp APP_ID=lidar_ground_cluster  APP_BUILD_ROOT="$RUN_QEMU_GROUND_ROOT"

make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=lidar_ground_cluster \
APP_BUILD_ROOT="$RUN_QEMU_GROUND_ROOT"

make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry \
EXPERIMENT=apps/scan_odometry/config/experiments/provided-standard.yaml \
APP_BUILD_ROOT="$RUN_QEMU_SCAN_PROVIDED_ROOT"

make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry \
EXPERIMENT=apps/scan_odometry/config/experiments/pcl-icp-standard.yaml \
APP_BUILD_ROOT="$RUN_QEMU_SCAN_ICP_ROOT"
```

### 板卡

```Shell
RUN_BOARD_ID=$(date -u +%Y%m%d)-$$
```

```Shell
RUN_BOARD_ROOT="$PWD/tmp/e2e/runs/board/$RUN_BOARD_ID"
mkdir -p "$RUN_BOARD_ROOT"

RUN_BOARD_GROUND_ROOT="$RUN_BOARD_ROOT/ground"
mkdir -p "$RUN_BOARD_GROUND_ROOT"

RUN_BOARD_SCAN_PROVIDED_ROOT="$RUN_BOARD_ROOT/scan-provided"
mkdir -p "$RUN_BOARD_SCAN_PROVIDED_ROOT"

RUN_BOARD_SCAN_ICP_ROOT="$RUN_BOARD_ROOT/scan-icp"
mkdir -p "$RUN_BOARD_SCAN_ICP_ROOT"
```

```Shell
GROUND_BOARD_ID="ground-$RUN_BOARD_ID"
SCAN_PROVIDED_BOARD_ID="scan-provided-$RUN_BOARD_ID"
SCAN_ICP_BOARD_ID="scan-icp-$RUN_BOARD_ID"
```

```Shell
make -C test-rvv/e2e --no-print-directory board_run_fresh \
APP_ID=lidar_ground_cluster APP_BUILD_ROOT="$RUN_BOARD_GROUND_ROOT" \
BOARD_COLLECTION_ID="$GROUND_BOARD_ID"

make -C test-rvv/e2e --no-print-directory board_run_fresh \
APP_ID=scan_odometry BOARD_EXPERIMENT=apps/scan_odometry/config/experiments/provided-standard.yaml \
APP_BUILD_ROOT="$RUN_BOARD_SCAN_PROVIDED_ROOT" \
BOARD_COLLECTION_ID="$SCAN_PROVIDED_BOARD_ID"

make -C test-rvv/e2e --no-print-directory board_run_fresh \
APP_ID=scan_odometry BOARD_EXPERIMENT=apps/scan_odometry/config/experiments/pcl-icp-standard.yaml \
APP_BUILD_ROOT="$RUN_BOARD_SCAN_ICP_ROOT" \
BOARD_COLLECTION_ID="$SCAN_ICP_BOARD_ID"
```

```Shell
make -C test-rvv/e2e --no-print-directory board_run \
  APP_ID=lidar_ground_cluster \
  BOARD_EXISTING_DEPLOYMENT_PATH=<exact-existing-deployment-path> \
  BOARD_EXISTING_DEPLOYMENT_ROOT=<matching-local-deployment-root> \
  BOARD_COLLECTION_ID=<new-collection-id>
```

### 查看正确性结果

`board_result` 只读 `log/board/<APP_ID>/<BOARD_COLLECTION_ID>/<BOARD_COLLECTION_ID>-correctness/correctness-report.jsonl`，
逐帧显示 `[PASS]`/`[FAIL]` 和通过数；有失败时返回非零。不连板卡、不写文件、可反复执行。
`BOARD_COLLECTION_ID` 必须是**已抓回**的那个 id：

```Shell
make -C test-rvv/e2e --no-print-directory board_result \
  APP_ID=lidar_ground_cluster BOARD_COLLECTION_ID="$GROUND_BOARD_ID"

make -C test-rvv/e2e --no-print-directory board_result \
  APP_ID=scan_odometry BOARD_COLLECTION_ID="$SCAN_PROVIDED_BOARD_ID"

make -C test-rvv/e2e --no-print-directory board_result \
  APP_ID=scan_odometry BOARD_COLLECTION_ID="$SCAN_ICP_BOARD_ID"
```

也可直接读任意报告，与执行 Make 的指令一样（不需要 Make，但要在**同一个 shell** 里先有 collection id 变量）：

```Shell
# GroundCluster
python3 test-rvv/e2e/scripts/show_board_result.py \
  "test-rvv/e2e/log/board/lidar_ground_cluster/$GROUND_BOARD_ID/$GROUND_BOARD_ID-correctness/correctness-report.jsonl"
# ScanOdometry 两个模式各有自己的 collection id
python3 test-rvv/e2e/scripts/show_board_result.py \
  "test-rvv/e2e/log/board/scan_odometry/$SCAN_PROVIDED_BOARD_ID/$SCAN_PROVIDED_BOARD_ID-correctness/correctness-report.jsonl"

python3 test-rvv/e2e/scripts/show_board_result.py \
  "test-rvv/e2e/log/board/scan_odometry/$SCAN_ICP_BOARD_ID/$SCAN_ICP_BOARD_ID-correctness/correctness-report.jsonl"
```

路径形状固定，只有两处会变：

```
test-rvv/e2e/log/board/<APP_ID>/<COLLECTION_ID>/<COLLECTION_ID>-correctness/correctness-report.jsonl
                    └─ 应用 ─┘ └──── 同一个 collection id 出现两次 ────┘
```

- `<APP_ID>` 是 `lidar_ground_cluster` 或 `scan_odometry`；
- `<COLLECTION_ID>` 就是 `board_run_fresh` 时传给 `BOARD_COLLECTION_ID` 的值
  （例如 `ground-<run-id>`、`scan-provided-<run-id>`）；**同一个 id 在路径里出现两次**，
  所以写成 `"$VAR/$VAR-correctness/..."`；
- **整段路径加双引号**，变量为空时展开成 `-correctness` 更容易看错；
- 该脚本只接受**单个文件**：传目录，或让 glob 展开成多个文件，都会报错；
  `app_id` 从报告内容读取，不需要额外传应用名。

### 板卡测量

`board_benchmark` 复用**已通过正确性**的部署，不编译、不部署。默认每侧预热 3 次、每帧交替 10 对，
在同一 CPU 上跑 baseline/RVV；比值是 `median(baseline_ms) / median(RVV_ms)`，大于 1 表示该帧 RVV 较快。

必填 `BOARD_DEPLOYMENT_ID`（**部署 id**，不是结果 id）。它有三条硬前置检查：

- `log/board/<APP_ID>/<BOARD_DEPLOYMENT_ID>/<BOARD_DEPLOYMENT_ID>-correctness/correctness-report.jsonl`
  必须存在且**全部通过**，否则报「指定部署的板卡正确性报告未全部通过」；
- 本机 `build/board-deploy/<APP_ID>/<BOARD_DEPLOYMENT_ID>/order.tsv` 必须存在；
- 远端 `$PCL_RVV_BOARD_REMOTE_PATH/<APP_ID>/<BOARD_DEPLOYMENT_ID>` 必须存在（preflight `test -d`）。

`BOARD_BENCHMARK_ID` 默认自动生成 `benchmark-<UTC时间戳>`，决定本地报告目录
`log/board/<APP_ID>/<BOARD_BENCHMARK_ID>/`（含 `report.txt`、`summary.json`、每次运行的 stdout/stderr 和状态表）；
远端只在现有部署的 `output/<BOARD_BENCHMARK_ID>/` 新增目录。该目录同样禁止覆盖，重跑要用新 id。

`board_benchmark` **不读 `APP_BUILD_ROOT`**，所以不必传。

```
# 三组部署 id 重跑后要换成当次通过正确性的 id
DEPLOYED_GROUND_ID=$GROUND_BOARD_ID
DEPLOYED_SCAN_PROVIDED_ID=$SCAN_PROVIDED_BOARD_ID
DEPLOYED_SCAN_ICP_ID=$SCAN_ICP_BOARD_ID
```

```Shell
cd <pcl-repo-root>
# export SSH_AUTH_SOCK=<ssh-agent-socket>
export PCL_RVV_BOARD_USER=<ssh-user>
export PCL_RVV_BOARD_HOST=<board-host>
export PCL_RVV_BOARD_REMOTE_PATH=<remote-root>

make -C test-rvv/e2e --no-print-directory board_benchmark \
  APP_ID=lidar_ground_cluster BOARD_DEPLOYMENT_ID="$DEPLOYED_GROUND_ID"

make -C test-rvv/e2e --no-print-directory board_benchmark \
  APP_ID=scan_odometry BOARD_DEPLOYMENT_ID="$DEPLOYED_SCAN_PROVIDED_ID"

make -C test-rvv/e2e --no-print-directory board_benchmark \
  APP_ID=scan_odometry BOARD_DEPLOYMENT_ID="$DEPLOYED_SCAN_ICP_ID"
```

可选覆盖（默认 `BOARD_BENCHMARK_PAIRS=10`、`BOARD_BENCHMARK_WARMUPS=3`，上限 50 / 20；
报告语言用 `BOARD_REPORT_LANG=en|zh`，默认英文）：

```Shell
make -C test-rvv/e2e --no-print-directory board_benchmark \
  APP_ID=lidar_ground_cluster BOARD_DEPLOYMENT_ID="$DEPLOYED_GROUND_ID" \
  BOARD_BENCHMARK_ID=benchmark-my-id \
  BOARD_BENCHMARK_PAIRS=10 BOARD_BENCHMARK_WARMUPS=3
```

说明：

- 测量**不自动复跑**。数字小幅波动但决策桶不变时不要反复重跑；
- 两侧都启用 Eigen RVV 和编译器自动向量化，RVV 侧额外定义 `__RVV10__`，
  所以这是**显式 RVV 构建开关的增量**，不是「纯标量 vs RVV」，也不能仅靠计时定位到某个 helper；
- 原始 `report.txt`/`summary.json`/JSONL 属于本地运行产物，不随发布树分发。

### 重跑

> 同一组 id 重跑前：`make -C test-rvv/e2e clean-runs`（本地）+ `board_clean`（远端）。

`board_run_fresh` 与各采集器都拒绝复用已有路径，所以重跑要先清三处：本地应用构建树与
collection（`clean-runs`）、板卡上的部署目录（`board_clean`）。PCL profile 不用重建。
详见[运行指南](runbook.zh.md)的清理一节。

板卡运行区分两类标识，不要混用：

| 参数                               | 作用                             | 取值要求                      |
| ---------------------------------- | -------------------------------- | ----------------------------- |
| `BOARD_EXISTING_DEPLOYMENT_PATH` | 跑板卡上哪份部署（远端绝对路径） | 必须是**已存在**的部署  |
| `BOARD_EXISTING_DEPLOYMENT_ROOT` | 用本机哪份 runtime tree 做比对   | 同一份部署的本机副本          |
| `BOARD_COLLECTION_ID`            | 本次结果写到哪                   | 必须是**没用过**的新 id |

`board_run_fresh` 是「编译 + 部署 + 运行」一条龙，三者共用一个新 id；`board_run` 只做
「运行 + 抓回 + 比对」，不编译也不部署，所以**部署 id 和结果 id 可以不同**，
而且 `board_run` 完全不读 `APP_BUILD_ROOT`。

禁止覆盖的四处：`build/board-deploy/<app>/<id>/`、`log/board-workflow/<app>/<id>/`、
`log/board/<app>/<id>/`、远端 `<remote>/<app>/<id>/`。

#### 只重跑（远端部署还在）

不编译、不部署，用旧的部署 id + 新的结果 id：

```Shell
cd <pcl-repo-root>
export SSH_AUTH_SOCK=<ssh-agent-socket>
export PCL_RVV_BOARD_REMOTE_PATH=<remote-root>

DEPLOYED_ID=<已部署的-collection-id>            # 远端与本机 runtime tree 都在的那一个
NEW_ID="rerun-$(date -u +%Y%m%dT%H%M%SZ)-$$"    # 只决定本次结果写到哪

make -C test-rvv/e2e --no-print-directory board_run \
  APP_ID=lidar_ground_cluster \
  BOARD_EXISTING_DEPLOYMENT_PATH="$PCL_RVV_BOARD_REMOTE_PATH/lidar_ground_cluster/$DEPLOYED_ID" \
  BOARD_EXISTING_DEPLOYMENT_ROOT="$PWD/test-rvv/e2e/build/board-deploy/lidar_ground_cluster/$DEPLOYED_ID" \
  BOARD_COLLECTION_ID="$NEW_ID"
```

#### 重新部署再跑（远端部署已被删除）

`board_deploy` 不编译，但会**读取** `APP_BUILD_ROOT` 下已编译好的
`<app>/<baseline|rvv>/app/<binary>`；指向空目录会报
`baseline application binary is unavailable`。这里用同一个新 id 先部署再运行：

```Shell
cd <pcl-repo-root>
export SSH_AUTH_SOCK=<ssh-agent-socket>
export PCL_RVV_BOARD_REMOTE_PATH=<remote-root>
export APP_BUILD_ROOT="$PWD/test-rvv/e2e/build/apps"   # 已含 baseline+rvv 编译产物

NEW_ID="ground-$(date -u +%Y%m%dT%H%M%SZ)-$$"

make -C test-rvv/e2e --no-print-directory board_deploy \
  APP_ID=lidar_ground_cluster \
  APP_BUILD_ROOT="$APP_BUILD_ROOT" \
  BOARD_COLLECTION_ID="$NEW_ID"

make -C test-rvv/e2e --no-print-directory board_run \
  APP_ID=lidar_ground_cluster \
  BOARD_EXISTING_DEPLOYMENT_PATH="$PCL_RVV_BOARD_REMOTE_PATH/lidar_ground_cluster/$NEW_ID" \
  BOARD_EXISTING_DEPLOYMENT_ROOT="$PWD/test-rvv/e2e/build/board-deploy/lidar_ground_cluster/$NEW_ID" \
  BOARD_COLLECTION_ID="$NEW_ID"
```

路径由 `Makefile`、`board.mk` 和本机 `config.mk` 共同决定。

### 清理

`board_run_fresh` 与各采集器都**拒绝复用**已有路径，所以「同一组 id 再跑一遍」必须先把
三处清空。清理分三档，按要清的层选：

| Target             | 删除                                                                                             | 保留                                |
| ------------------ | ------------------------------------------------------------------------------------------------ | ----------------------------------- |
| `clean`          | `build/riscv`、`build/quality-presence-contract.jsonl`、`log/qemu`、`log/board-workflow` | PCL profiles、板卡证据、`tmp/e2e` |
| `clean-runs`     | `build/apps`、`build/board-deploy`、`tmp/e2e/runs`、`log/board`、`log/board-workflow`  | **`build/profiles`**        |
| `clean-profiles` | `build/profiles`、`log/board`                                                                | 其余全部                            |

三者都不触碰板卡远端目录，也不删除 `data/generated/`（合成数据可复用）。

**本地：重放整份指南**

```Shell
make -C test-rvv/e2e --no-print-directory clean-runs DRY_RUN=1   # 先看会删什么
make -C test-rvv/e2e --no-print-directory clean-runs
```

删掉应用构建树、本地部署树、本地 collection 与运行目录之后，原来的
`APP_BUILD_ROOT` / `BOARD_COLLECTION_ID` 可以再次使用。PCL profile 不删——它要二十多分钟
重建，只有换工具链或依赖时才需要 `clean-profiles`。

**远端：同一 id 重新部署**

`board_run_fresh` 要求远端部署路径不存在，所以每个 app 的旧部署要单独清：

```Shell
make -C test-rvv/e2e --no-print-directory board_clean \
  APP_ID=lidar_ground_cluster BOARD_COLLECTION_ID="$GROUND_BOARD_ID" DRY_RUN=1
make -C test-rvv/e2e --no-print-directory board_clean \
  APP_ID=lidar_ground_cluster BOARD_COLLECTION_ID="$GROUND_BOARD_ID"
```

它只删 `<PCL_RVV_BOARD_REMOTE_PATH>/<APP_ID>/<BOARD_COLLECTION_ID>`：`PCL_RVV_BOARD_REMOTE_PATH`
必须非空且绝对，目标路径必须是该根下 `<APP_ID>/` 的绝对子目录，否则直接拒绝。
不想删远端时，换一个新的 `BOARD_COLLECTION_ID` 也能达到同样效果。

**只清 QEMU / 编译产物**

```Shell
make -C test-rvv/e2e --no-print-directory clean
```

保留 profiles 与板卡证据，适合「只想重编译 C++ contract 或重跑 QEMU」。

**完整的「重来一次」顺序**

```Shell
make -C test-rvv/e2e --no-print-directory clean-runs

make -C test-rvv/e2e --no-print-directory board_clean \
  APP_ID=lidar_ground_cluster BOARD_COLLECTION_ID="$GROUND_BOARD_ID"
make -C test-rvv/e2e --no-print-directory board_clean \
  APP_ID=scan_odometry BOARD_COLLECTION_ID="$SCAN_PROVIDED_BOARD_ID"
make -C test-rvv/e2e --no-print-directory board_clean \
  APP_ID=scan_odometry BOARD_COLLECTION_ID="$SCAN_ICP_BOARD_ID"

# 然后从「运行」一节重新执行即可，id 可沿用。
```

`board_clean` 只按 `<app>/<collection-id>` 定位，所以 app 必须写对：三个 id 里前两个是
`lidar_ground_cluster` 与 `scan_odometry`，第三个也是 `scan_odometry`（区别在 experiment，
不在 app）。

## 配置说明（如何清理）

### 本地日志路径

在 Makefile 中：

```Shell
QEMU_SUMMARY ?= $(E2E_ROOT)/log/qemu/qemu-smoke-$(COMMAND_LOG_RUN_ID).json
QEMU_SMOKE_LOG_ROOT ?= $(E2E_ROOT)/log/qemu/qemu-smoke-workflow-$(COMMAND_LOG_RUN_ID)
TEST_CPP_LOG_ROOT ?= $(E2E_ROOT)/log/qemu/test-cpp-$(COMMAND_LOG_RUN_ID)
RELEASE_LOG_ROOT ?= $(E2E_ROOT)/log/release/check-release-$(COMMAND_LOG_RUN_ID)
```

`COMMAND_LOG_RUN_ID` 是 UTC 时间戳，因此每次运行产生新日志目录。

板卡路径在 board.mk 中：

```Shell
BOARD_OUTPUT_ROOT ?= $(E2E_ROOT)/log/board/$(APP_ID)
BOARD_WORKFLOW_LOG_ROOT ?= $(E2E_ROOT)/log/board-workflow/$(APP_ID)/$(BOARD_COLLECTION_ID)
BOARD_LOCAL_COLLECTION_ROOT = $(BOARD_OUTPUT_ROOT)/$(BOARD_COLLECTION_ID)
```

因此板卡本地结果为：

```
test-rvv/e2e/log/board/<APP_ID>/<BOARD_COLLECTION_ID>/
test-rvv/e2e/log/board-workflow/<APP_ID>/<BOARD_COLLECTION_ID>/
```

### 本地部署路径

```
BOARD_DEPLOY_PATH ?= $(E2E_ROOT)/build/board-deploy/$(APP_ID)
BOARD_DEPLOYMENT_PATH ?= $(BOARD_DEPLOY_PATH)/$(BOARD_COLLECTION_ID)
```

对应：

```
test-rvv/e2e/build/board-deploy/<APP_ID>/<BOARD_COLLECTION_ID>/
```

### 远端板卡路径

```
BOARD_REMOTE_PATH ?= $(PCL_RVV_BOARD_REMOTE_PATH)
BOARD_REMOTE_DEPLOYMENT_PATH ?= $(BOARD_REMOTE_PATH)/$(APP_ID)/$(BOARD_COLLECTION_ID)
```

例如：

```
<remote-root>/lidar_ground_cluster/<collection-id>/
```

部署时由 `deploy_board` 执行：

```
mkdir -p <远端根>/<app_id>
mkdir <远端根>/<app_id>/<collection_id>
rsync ...
```

运行板卡时，远端 runner 再创建：

```
<deployment>/output/<collection-id>-correctness/
```

### 参数在哪里设置

本机板卡连接参数放在被忽略的：

```
test-rvv/e2e/config.mk
```

变量名是：

```
PCL_RVV_BOARD_USER := <ssh-user>
PCL_RVV_BOARD_HOST := <board-host>
PCL_RVV_BOARD_REMOTE_PATH := <remote-root>
```

默认变量可以被命令行覆盖：

```
make -C test-rvv/e2e board_run_fresh \
  APP_ID=lidar_ground_cluster \
  APP_BUILD_ROOT=<new-app-build-root> \
  BOARD_COLLECTION_ID=<unique-id>
```

优先级通常是：Makefile 默认值、`config.mk`、命令行参数。`BOARD_COLLECTION_ID` 默认会生成 `board-<UTC时间>`，但建议运行时显式指定唯一名称。
