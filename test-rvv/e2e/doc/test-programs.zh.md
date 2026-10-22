# 测试程序说明

本文说明 E2E harness 实际运行了哪些程序、这些程序各自做了什么、以及 correctness
（正确性）测试与 benchmark（性能测试）运行的程序有什么区别。数据本身的构成见
[数据源说明](data-sources.zh.md)。

## 1. 三类被运行的东西

| 层 | 程序 | 何时运行 | 产出 |
| --- | --- | --- | --- |
| 主机合同 | 共享 Python suite + 两个应用的 app-local Python 测试 | `test_python` | 通过/失败，无数据输出 |
| 主机 C++ 合同 | GroundCluster `tests/test_pipeline.cpp` | `test_cpp` | QEMU 下的测试二进制退出码与日志 |
| 应用本身 | `lidar_ground_cluster`、`scan_odometry` 两个二进制 | `qemu_smoke`、`board_run*`、`board_benchmark` | 每帧一行 JSONL |

前两类是**测试程序**，它们不产出业务结果，只验证合同。第三类是**被测试的应用**，
所有 correctness 和性能证据都来自它。本文主要讲第三类。

## 2. 应用程序做什么

两个应用都是“读一帧输入 → 跑一条 PCL 流水线 → 输出一行 JSONL”的离线程序。
它们不联网、不读配置文件（配置在构建期被展开成命令行参数）、不循环处理多帧：
**每帧是一次独立的进程调用**。

### 2.1 GroundCluster

`apps/lidar_ground_cluster/src/main.cpp` 的流程：

1. 解析并白名单校验命令行参数，把实验配置（ROI、VoxelGrid 叶尺寸、SAC 参数、
   聚类参数）展开成具体数值；未知参数、重复参数、非法数值一律失败关闭；
2. 从 `--adapter` 选择输入适配器：`synthetic_pcd` 读二进制 PCD 加真值 JSON，
   `semantickitti` 读 `.bin` 加 `.label`；
3. 调用 `LidarPipeline::run` 跑业务流水线；
4. 在 correctness 模式下额外调用 `evaluateTruth` 计算真值质量，质量不达标会把整体状态改成错误；
5. 把结果序列化成单行 JSONL 输出到 stdout。

流水线本身（`src/pipeline.cpp`）依次做：非有限点清理 → ROI 裁剪 → PCL VoxelGrid
降采样 → 体素来源重建 → PCL SAC/RANSAC 平面拟合 → 地面掩码与移除 →
PCL KdTree 欧氏聚类 → 规范排序 → 计时。每一步都保留**源点身份**
（source point ID），所以下游能验证“结果点来自输入的哪个点”。

### 2.2 ScanOdometry

`apps/scan_odometry/src/main.cpp` 的流程：

1. 第一个位置参数是 `mode`（`provided` 或 `pcl_icp`），之后是 `--name value` 对；
2. 读 source/target PCD，重算字节 SHA-256，与命令行传入的期望哈希比对；
3. 按 mode 走不同路径（见第 3 节）；
4. 用 `truth_pose` 计算旋转误差和平移误差，写入输出；
5. 输出单行 JSONL。

### 2.3 两侧二进制的关系

baseline 和 RVV 是**同一份源码编译出的两个二进制**，使用相同的 ISA、ABI、依赖根、
Eigen RVV 和编译器自动向量化设置。唯一差别是：

- baseline：`pcl_explicit_rvv=false`；
- RVV（报告里也叫 `candidate`）：`pcl_explicit_rvv=true`，PCL 库和应用模板编译额外定义
  `__RVV10__`。

因此所有对比都是**显式 RVV 构建开关的增量**，不是“纯标量 vs RVV”。baseline 侧本身
也带向量化，这一点在解读任何比值时都必须记住。

## 3. ScanOdometry 的 `provided` 与 `pcl_icp`

这是 evaluation 里最容易误读的一处，需要单独说明。

| | `provided` | `pcl_icp` |
| --- | --- | --- |
| 对应关系来源 | 外部提供的 TSV 文件 | PCL `CorrespondenceEstimation` 搜索 |
| 是否搜索最近邻 | 否 | 是，每轮迭代重新搜索 |
| 是否迭代 | 否，一次 SVD 求解 | 是，最多 30 轮，带收敛判据 |
| 输入额外要求 | `--correspondence-tsv` 与 `--correspondence-sha256` | 无；带这两个参数会直接报错 |
| 输出 `iteration_count` | 0 | 2–3 |
| 输出 `search_call_attempted` | false | true |
| 主要成本 | `rigid_svd_ms`（应用模板路径） | `correspondence_build_ms`（PCL 动态库搜索） |

两者共用的部分是：输入门禁、协方差秩退化检查、`TransformationEstimationSVD`
刚体求解、残差校验和计时字段。

**为什么两者的运行结果看起来不一致。** 它们不是同一个实验的两次重复，而是两个不同的
算法入口，差异有三个来源：

1. **对应关系不同。** `provided` 用预先算好的 TSV，行数固定（`correct` case 为 20 行）；
   `pcl_icp` 每轮重新搜索，对应关系由搜索距离阈值 `max_correspondence_distance_m=3.0`
   决定。同一个 case 下两者可能选出不同的点对。
2. **迭代次数不同。** `pcl_icp` 会迭代到收敛（实测 2–3 轮），每轮都重新搜索并累加增量位姿；
   `provided` 只解一次。`pcl_icp` 因此有更多次 PCL 调用，`pcl_call_ms` 也更高。
3. **成本结构不同。** `provided` 的主要成本落在 `rigid_svd_ms`，而 SVD 是通过应用侧模板
   实例化的，代码生成在应用里；`pcl_icp` 的主要成本落在 PCL 动态库里的搜索。
   同样的 RVV 开关对这两处的收益天然不同。

所以两个 mode 的**组件比值不该互相比较，也不该和完整应用比值比较**：它们量的是不同的东西。
当前数据只能支持“在本次合成输入上，`provided` 的配准组件比值约 1.29–1.34x，
`pcl_icp` 约 1.08–1.09x”这一描述性陈述。

两个 mode 的输入字节刻意复用同一份 source/target PCD，只是 `sequence_index`、
`frame_pair_id` 和身份哈希不同，目的正是让差异来自算法路径而不是输入。

## 4. correctness 与 benchmark 的区别

这是第二个关键问题。结论是：**两者运行的是同一个程序、同一个二进制、同一组参数**，
区别只在执行次数、交替顺序和事后统计。

### 4.1 相同点

- 用同一个部署里的同一批二进制（baseline 与 candidate）；
- 用 `order.tsv` 里同一份 `args/*.args` 参数文件；
- 都追加 `--timing-mode correctness`；
- 都读同一行 JSONL 输出。

### 4.2 不同点

| | correctness | benchmark |
| --- | --- | --- |
| 入口 | `qemu_smoke`、`board_run_fresh`、`board_run` | `board_benchmark` |
| 每帧每侧运行次数 | 1 次 | 3 次预热 + 10 对交替测量 |
| 运行顺序 | 按 `order.tsv` 顺序 | 逐对交替：奇数对 baseline→candidate，偶数对 candidate→baseline |
| 是否比较业务字段 | 是，走 adapter comparator | 否，只读计时字段 |
| 是否要求先通过 correctness | 不适用 | 是，报告未全部通过会拒绝运行 |
| 是否重新构建/部署 | `board_run_fresh` 会，`board_run` 不会 | 不会，复用已有部署 |
| 证据角色 | 正确性证据 | 一轮描述性测量，**不产生性能结论** |
| QEMU 是否参与 | 是（`qemu_smoke`） | 否，只在板卡上跑 |

交替顺序的意义是：如果只按 “baseline 全部跑完再跑 RVV”，温度、频率或缓存状态的漂移
会被系统性地算进某一侧。交替可以把这个漂移摊到两侧，但它**不能**消除漂移，所以
`pair range`（配对范围）才是判断稳定性的关键字段——范围跨过 1x 就说明方向不一致。

### 4.3 为什么 correctness 不能当性能用

- 每帧每侧只跑 1 次，没有预热，首次运行的页错误、缓存冷启动都计入了；
- 没有配对交替，两侧不在同一时间窗口内；
- QEMU 是模拟器，时间与真实硬件无关。

因此 `qemu_smoke` 只证明“本轮 binary 能跑、输出能被解析、两侧业务结果一致”，
`board_run*` 只证明“在目标板上也是这个结论”。任何计时数字都不进入性能结论。

### 4.4 为什么 benchmark 也不能直接下性能结论

`board_benchmark` 确实在真实板卡上、带预热、带交替配对，比 correctness 强得多。
但它仍然是**一轮 collection**：复跑预算为 0，决策桶是 `descriptive_only`。
当前三组测量的完整应用比值都接近 1x，且多数帧的十对比值方向混合（`MIXED`）。
按有界复跑规则，这只能写成“当前合成输入上的描述性结果”，不能写成稳定加速或没有加速。

## 5. 从命令到结果的完整链路

以 GroundCluster 的板卡正确性为例：

```
board_run_fresh
  ├─ build_baseline / build_rvv          编译两侧应用 binary
  ├─ prepare_board_deploy                组装最小 runtime 树（binary、动态库、loader、
  │                                      data/、args/、order.tsv、阈值、quick runner）
  ├─ board_preflight                     校验 SSH 与精确部署路径
  ├─ deploy_board                        rsync 到板卡
  ├─ run_board_quick                     板卡上逐帧执行 baseline/candidate，
  │                                      写 run-status.tsv 与每侧 stdout/stderr
  ├─ fetch_board_logs                    抓回本次输出
  └─ runner.correctness board-collection
         ├─ 解析每帧单行 JSONL
         ├─ 加载 app_id 对应的 RuntimeAdapter
         ├─ 按帧配对两侧输出
         └─ 调用应用业务 comparator，生成 correctness-report.jsonl
```

任何一步失败（编译、部署、SSH、执行、解析、比较）都会让整个命令以非零退出。
`board_benchmark` 复用这套部署，只替换最后一步为“预热 + 交替配对 + 统计”。

## 6. 证据分层

| 证据 | 来自 | 能证明 | 不能证明 |
| --- | --- | --- | --- |
| Python/C++ 合同测试 | `test_python`、`test_cpp` | 解析、比较、失败传播、序列化合同 | 应用正确性、性能 |
| QEMU correctness | `qemu_smoke` | 本轮 binary 能跑、输出可解析、两侧业务一致 | 目标板行为、性能 |
| 板卡 correctness | `board_run_fresh`、`board_run` | 同一结论在目标板成立 | 性能 |
| 板卡测量 | `board_benchmark` | 本轮合成输入上的描述性差异 | 稳定收益、其它规模、真实点云、其它硬件 |

下一层永远不能由上一层推出。QEMU 通过不代表板卡通过，板卡 correctness 通过不代表有加速，
一轮测量有差异不代表稳定。
