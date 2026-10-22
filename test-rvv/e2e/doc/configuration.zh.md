# 配置说明

## 配置层次

配置分为 app-local（应用本地）运行配置和共享 harness 配置。Dataset/experiment 跟随应用
放在 `apps/<app_id>/config/`；构建、模块集合、板卡、共享 schema 和退出状态合同位于共享 `config/`。
文件位置决定期望类型，解析器不会只信任文件自报的 `config_type`。

| 目录 | 类型 | 主要内容 |
| --- | --- | --- |
| `apps/<app_id>/config/datasets` | `dataset` | adapter、版本、根变量、帧清单、输入哈希、真值能力和许可证 |
| `apps/<app_id>/config/experiments` | `experiment` | 数据集引用、规模、算法参数和正确性阈值 |
| `config/builds` | `build` | 向量化层、ISA、ABI、角色、模块集合引用和 binary 路径环境变量 |
| `config/pcl-module-sets` | `pcl_module_set` | PCL 模块选择；解析器验证名称、重复项和依赖闭包 |
| `config/boards` | `board` | 保留的配置解析合同；当前 board quick/fresh correctness 不消费其中的性能字段 |
| `config/schema` | schema | build、module set、board 和退出状态等共享合同的结构约束 |
| `config/contracts` | machine contract | 稳定退出类别、退出码和 cause policy（原因码策略） |

各类配置各自声明当前 schema version；build、dataset、experiment 和 module set 当前为
version 1，board 当前为 version 3。Dataset/experiment 的 schema 位于对应应用目录；退出状态是
独立 machine contract（机器合同）。
`runner.config`、`build_profile`、`pcl_module_set` 和 `runner.exit_status` 分别调用对应 validator，
拒绝未知字段、缺失字段、错误类型、非法枚举和非有限数值。实验还会检查 ROI 上下界、聚类
规模范围和跨配置真值能力。

## 数据集配置

数据集只保存根目录的环境变量名，不保存本机路径。`frame_manifest` 相对于数据根或配置合同
解析，`input_manifest_sha256` 绑定帧清单。合成数据额外冻结生成器版本、seed、规模档案和
场景族；实验的 profile 必须与合成数据集匹配。

SemanticKITTI 公共模板以 `data_availability: unavailable` 和全零 manifest hash 表示
“尚未提供真实数据”。准备器会在本地输出 `available` 配置和真实哈希，禁止直接修改公共
模板来伪造数据可用性。

## 实验配置

实验配置冻结：

- ROI 的 x、y、z 闭区间；
- VoxelGrid 叶尺寸；
- SAC 模型、方法、距离阈值、最大迭代数和固定 seed 策略；
- 欧式聚类容差与规模范围；
- ground Jaccard（地面交并比）、平面角度/偏移、聚类数、成员 IoU 和质心误差阈值；

解析器补充 full E2E、compute-only 计时和质量报告默认值。规范配置哈希覆盖 dataset、
experiment、build、可选 board、真值能力、输入清单哈希、固定 seed 和声明的环境变量名。

## 构建配置

| build id | PCL 显式 RVV | Eigen RVV | 自动向量化 | 用途 |
| --- | ---: | ---: | ---: | --- |
| `baseline` | 关 | 开 | 开 | 主基线 |
| `rvv` | 开 | 开 | 开 | 主候选 |

全部档案声明 `rv64gcv_zvl256b` 和 `lp64d`。构建入口为：

```bash
make -C test-rvv/e2e --no-print-directory build_baseline APP_ID=lidar_ground_cluster
make -C test-rvv/e2e --no-print-directory build_rvv APP_ID=lidar_ground_cluster
make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=lidar_ground_cluster
```

五个 build YAML 都显式引用 `pcl_module_set: e2e-full`。该集合包含现有 LiDAR 路径以及
`registration` 和它的 PCL 依赖；`normalized_cmake_args()` 从集合生成完整 `BUILD_<module>`
开关，Python 中不再保存第二份 profile 模块选择。

应用构建只读取已安装的 PCL 前缀，不隐式 configure/build PCL。每个应用 profile 目录独占创建；目录
已存在时命令失败，重试必须给出新的 `APP_BUILD_ROOT`。当前应用目录为：

```text
PROFILE_BUILD_ROOT/<build_id>/install/
APP_BUILD_ROOT/<app_id>/<build_id>/objects/
APP_BUILD_ROOT/<app_id>/<build_id>/app/<binary>
```

旧 profile/application manifest 不再读取、重放、验证或覆盖。PCL install 的新鲜度
由调用者负责；本轮构建只检查所需头文件、库、ISA/ABI 工具和真实动态依赖。

只展开第二应用命令可使用：

```bash
make -C test-rvv/e2e --no-print-directory -n build_baseline APP_ID=scan_odometry
```

这条命令不会构建，也不会修改应用源码；输出必须只选择 registration 应用目录。
`BOARD_COLLECTION_ID` 为每次新部署和抓回使用独立目录；它不是构建身份或认证参数。

上面的 `scan_odometry` 只是已注册应用的 dry-run 示例，不是固定第二应用。构建器只读取
`APP_ID` 对应描述符；新增应用不需要修改 Python 分支，只需提供描述符以及适用的 module set。

构建器与部署准备会为 ELF 解析固定 `LC_ALL=C`、`LANG=C` 并清空 `LANGUAGE`。真实缺少
PCL install、第三方动态库、sysroot loader 或应用输入时会失败，不寻找旧 binary 或最新产物。

board_run_fresh 使用本轮明确构建的 baseline/RVV binary 部署；board_run 只复用调用者指定的远端
部署和对应本地部署树。两种入口均使用 quick runner、抓回本次日志并由主机 adapter comparator
生成逐帧 correctness-report.jsonl。

## 板卡配置

当前正确性 runner 使用 `BOARD_CPU_LIST` 与固定超时逐帧执行；`config/boards` 中的 warmup、repetition、
bootstrap 和决策桶字段不进入 board correctness 命令，`board_benchmark` 的预热/配对次数由
`BOARD_BENCHMARK_WARMUPS` 和 `BOARD_BENCHMARK_PAIRS` 直接控制。正式性能、repeated、Doctor 与 ASM
入口不属于当前接口。

连接值仅从以下环境变量读取：

```text
PCL_RVV_BOARD_USER
PCL_RVV_BOARD_HOST
PCL_RVV_BOARD_REMOTE_PATH
```

SSH 使用非交互认证、严格 host key 和有限连接超时，不会把连接值写回公共配置。
应用构建、QEMU 和板卡入口不提供默认应用，调用时必须显式传入
`APP_ID=<registered-app-id>`。

## 本机配置

复制 `config.mk.example` 为被忽略的 `config.mk`，按本机环境填写：

```bash
cp test-rvv/e2e/config.mk.example test-rvv/e2e/config.mk
make -C test-rvv/e2e --no-print-directory check_config
```

本机具体值使用 `:=`。配置优先级从低到高为：Makefile 默认值、共享
`test-rvv/config.mk`、E2E 专用 `test-rvv/e2e/config.mk`、`make` 命令行变量。因此可以保留
一份共享依赖配置，再只在 E2E 配置中覆盖板卡或专用工具链值。

| 变量 | 应填写的内容 |
| --- | --- |
| `PCL_SRC_DIR` | 本机 PCL 源码根，目录下直接包含 `common/`、`filters/` 等模块 |
| `RV_INSTALL_DIR` | 本机 RISC-V 依赖根；位置任意，但子目录布局必须符合模板说明 |
| `PCL_INSTALL_ROOT` | 供直接 C++ 测试链接的 PCL 安装根，通常为 `$(RV_INSTALL_DIR)/pcl-rvv` |
| `CROSS_COMPILE` | 工具名前缀；脚本会追加 `gcc`、`g++`、`objdump`，所以必须保留末尾 `-` |
| `QEMU_RISCV64` | PATH 中的 `qemu-riscv64`，或该可执行文件的绝对路径 |
| `PCL_RVV_BOARD_USER` | SSH 用户名 |
| `PCL_RVV_BOARD_HOST` | SSH 可解析的主机名或地址 |
| `PCL_RVV_BOARD_REMOTE_PATH` | 板卡部署基路径；新部署会在其下追加 `<app-id>/<collection-id>` |
| `PCL_E2E_OUTPUT_FORMAT` | 可选：`auto`（默认）、`human` 或 `json`；`auto` 输出人读的一行摘要，即使 stdout 被重定向也一样（保存下来的日志是给人看的）。需要机器信封时显式设 `json` |
| `PCL_E2E_COLOR` | 可选：`auto`（默认）、`always` 或 `never`；只给状态标记和报告列上色，落盘的 `report.txt` 永远无色。`NO_COLOR` 与 `TERM=dumb` 优先 |
| `PCL_E2E_PROGRESS` | 可选：`auto`（默认）、`always` 或 `off`；控制长构建进度显示。有总量时是 ASCII 箭头条 `[===>   ]`，无总量时是旋转器；颜色只给已完成部分上色，不改变形状 |

`CROSS_COMPILE=riscv64-unknown-linux-gnu-` 仅在对应工具已位于 `PATH` 时可用。工具链不在
`PATH` 时应填写类似 `<toolchain-root>/bin/riscv64-unknown-linux-gnu-` 的绝对前缀；不能只填
`<toolchain-root>/bin`，也不能填以 `gcc` 结尾的完整命令。

`make -C test-rvv/e2e build_pcl` 用上面三个变量构建 PCL profile，输出到 `PROFILE_BUILD_ROOT`
（默认 `build/profiles`）；需要重建到别处时在命令行覆盖它。

`RV_INSTALL_DIR=$(PCL_SRC_DIR)/../riscv` 只是 PCL 与依赖为兄弟目录时的便利默认值，不是固定
要求。E2E profile 构建会在该根下寻找 `boost/`、`eigen-rvv/`、`gtest/`、`flann/`、
`lz4/`、`hdf5/`、`zlib/`、`libpng/` 和 `pcl-rvv/`；根目录放在其它位置时直接覆盖变量即可。

`PCL_RVV_BOARD_REMOTE_PATH` 是远端部署基路径。`board_run_fresh` 会在其下创建新的
<app-id>/<collection-id> 部署目录；`board_run` 使用调用者传入的准确已有部署路径，并要求
提供与远端部署相对应的 `BOARD_EXISTING_DEPLOYMENT_ROOT`。

```text
<remote-path>/<app-id>/<collection-id>/
├── run_board_quick.sh
├── deployment-files.list
├── correctness-thresholds.yaml
├── order.tsv
├── args/
├── bin/
├── lib/
└── data/
```

因此应选择板卡上可由 SSH 用户创建和写入的基路径，并为每次新运行使用新的
`BOARD_COLLECTION_ID`。复用已有部署时同时传入 BOARD_EXISTING_DEPLOYMENT_PATH 和
BOARD_EXISTING_DEPLOYMENT_ROOT；两个路径必须指向同一次部署，框架不会从远端路径猜测本地输入。
`make check_config` 会验证依赖目录、交叉编译器、`objdump` 和 QEMU，并打印实际采用的本机
路径；它不会输出板卡用户名、地址或远端目录。应用运行时还通过 build YAML 声明的环境
变量取得具体二进制与安装根。deployment-files.list 仅供主机 rsync 读取，不含文件摘要；
远端不会读取 application manifest 或 deployment manifest。

## 不可覆盖输出

运行、构建、分析和数据准备默认使用 atomic no-replace（原子且禁止覆盖）发布。目标路径
已存在时命令失败，而不是覆盖历史结果。同一实验的重跑必须使用新的 run 或 collection
identity；`build/`、`log/`、`.local/` 和 `data/generated/` 均不进入提交候选。
