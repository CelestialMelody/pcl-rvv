# ScanOdometry：应用级 RVV 证据与复现实验报告

## 当前状态

当前共享应用标识为 `app_id=scan_odometry`，正式 mode（模式）为 `provided` 与 `pcl_icp`。
本轮使用新的、互相独立的应用构建根，复用现有 baseline/RVV PCL install，完成三组证据：

| 证据 | `provided` | `pcl_icp` |
| --- | --- | --- |
| QEMU correctness | 3/3 通过 | 3/3 通过 |
| 板卡 correctness | 3/3 通过 | 3/3 通过 |
| 板卡配对测量（完整应用中位数比值） | 0.965–1.032x，全部 MIXED | 1.003–1.037x，全部 MIXED |

两个 mode 的 QEMU summary 均为 `evidence_role=qemu_correctness`，所有帧 `correctness_pass=true`。
板卡报告位于 `log/board/<app_id>/<collection-id>/<collection-id>-correctness/`，包含运行状态、
stdout/stderr 和主机 comparator 报告；目录名由各次运行的 `BOARD_COLLECTION_ID` 决定，属于被 git
忽略的本地运行产物，不随发布树分发。两组均复用既有 baseline/RVV PCL install，没有重建 PCL。

结果 fingerprint/checksum 及共享 `CommonFrameEnvelope` 中的结果指纹已删除；输入 source SHA、
真实 PCD/TSV SHA、canonical pair identity、严格 JSONL parser、帧/侧配对和 app comparator 保留。
QEMU/单次板卡正确性计时不构成性能结论。

因此：

    performance_conclusion_allowed = false
    decision_bucket = null

## 摘要

ScanOdometry 是一个以点云帧对为输入、估计两帧之间刚体变换的应用。它有两条互不相同的算法路径：
`provided` 使用外部提供的对应关系表加一次 SVD 求解；`pcl_icp` 使用 PCL 的对应关系搜索并迭代
（实测 2–3 轮）到收敛。两者共用输入门禁、协方差秩退化检查、SVD 刚体求解和残差校验。

本轮三组证据都复用既有 PCL install：

- 两个 mode 各在 3 个合成帧对上通过 QEMU 和板卡 correctness；
- 同一批已通过正确性的部署上各做了一轮有界板卡配对测量；
- 测量显示完整应用比值接近 1x 且每帧方向混合，但**配准组件**显示出更明显的差异。

## 1. 背景与项目目的

### 1.1 应用背景

ScanOdometry 处理的是“帧对”：一帧 source 点云、一帧 target 点云，以及（`provided` 模式下）
两者之间的对应关系。应用估计把 source 变换到 target 的刚体变换，并报告旋转误差、平移误差和
残差。当前输入是仓库内的确定性合成 fixture，范围为 `pcl::PointXYZ`、`Scalar=float`、
dense xyz AoS，有效对应点数下限 16。数据构成见[数据源说明](../../../doc/data-sources.zh.md)。

### 1.2 当前证据范围

1. baseline/RVV 应用从显式 PCL install 编译到独立的新应用构建目录。
2. 两个 mode 各 3 个合成帧对完成 app-local Python 合同、QEMU correctness 和板卡 correctness。
3. 在同一批已通过正确性的部署上，两个 mode 各完成一轮有界板卡配对测量。
4. 区分“应用能正确运行”“采集完成”和“性能证据获得许可”这三个不同结论。

当前工作没有修改 PCL 生产源码，也没有把诊断证据升级为 production adoption（生产采纳）。

## 2. 系统设计

### 2.1 输入、配置与输出合同

应用描述符位于 [app.yaml](../app.yaml)。它声明：

| 项目 | 当前定义 |
| --- | --- |
| 应用 ID | scan_odometry |
| 可执行文件 | scan_odometry |
| mode | provided、pcl_icp |
| 点类型 | pcl::PointXYZ |
| Scalar | float |
| 布局 | dense xyz AoS |
| 实验输入 | config/experiments/provided-standard.yaml、pcl-icp-standard.yaml |
| PCL 模块 | 2d、common、features、filters、kdtree、octree、registration、sample_consensus、search |

应用输出包含 frame pair identity、`mode`、`result_status`、`correspondence_count`、
`iteration_count`、`converged`、`estimated_pose`、误差字段、残差和计时字段。
应用启动时会重算 source/target PCD 与 provided TSV 的字节 SHA-256，并与命令行传入的期望值比对。

### 2.2 两条算法路径

`provided`（[src/pipeline.cpp](../src/pipeline.cpp) 的 `runProvided`）：

    TSV 行校验 -> 构造 PCL correspondences -> source/target 协方差秩检查
      -> TransformationEstimationSVD 一次求解 -> transformPointCloud -> 残差校验

`pcl_icp`（同文件的 `runPclIcp`）：

    初始位姿变换 -> 循环（最多 30 轮）：
      CorrespondenceEstimation 搜索最近邻（距离阈值 3.0）
      -> 对应关系校验 -> 协方差秩检查 -> SVD 求增量 -> 累加位姿
      -> 残差计算 -> 收敛判据（平移/旋转/适应度）
    收敛则返回，否则继续；耗尽迭代则报 max_iterations_reached

两者共用 `covarianceRank`（协方差秩退化检查）、`rigidTransformIsValid`（刚体合法性检查）
和 `validateSearchCorrespondences` / `buildProvidedCorrespondences` 的失败关闭校验。

### 2.3 当前构建与部署

baseline 和 RVV 使用相同 ISA、ABI、依赖根和 PCL module set。主要差异是：

- baseline：pcl_explicit_rvv=false；
- RVV：pcl_explicit_rvv=true。

## 3. `provided` 与 `pcl_icp` 的区别，以及结果为何不一致

这是本文最需要讲清的一点。两个 mode **不是同一个实验的两次重复**，而是两个不同的算法入口。

| | `provided` | `pcl_icp` |
| --- | --- | --- |
| 对应关系来源 | 外部提供的 TSV 文件 | PCL `CorrespondenceEstimation` 搜索 |
| 是否搜索最近邻 | 否 | 是，每轮迭代重新搜索 |
| 是否迭代 | 否，一次 SVD 求解 | 是，最多 30 轮，带收敛判据 |
| 输入额外要求 | `--correspondence-tsv` 与 `--correspondence-sha256` | 无；带这两个参数会直接报错 |
| 实测 `iteration_count` | 0 | 2–3 |
| `search_call_attempted` | false | true |
| 主要成本落点 | `rigid_svd_ms`（应用模板实例化） | `correspondence_build_ms`（PCL 动态库搜索） |

差异有三个来源：

1. **对应关系不同。** `provided` 用预先算好的 TSV，行数固定（`correct` case 为 20 行，
   `dropout` 为 16 行）；`pcl_icp` 每轮重新搜索，点对由距离阈值决定。同一个 case 下两者
   可能选出不同的点对，因此估计出的位姿在浮点意义上不完全相同。
2. **迭代次数不同。** `pcl_icp` 迭代到收敛，每轮重新搜索并累加增量位姿，PCL 调用次数更多；
   `provided` 只解一次。
3. **成本结构不同。** `provided` 的主要成本是应用侧模板实例化的 SVD；`pcl_icp` 的主要成本
   是 PCL 动态库里的搜索。同样的 RVV 构建开关作用在这两处，收益天然不同。

两个 mode 的输入字节刻意复用同一份 source/target PCD，只有 `sequence_index`、
`frame_pair_id` 和身份哈希不同，目的正是让差异来自算法路径而不是输入。

**因此：两个 mode 的组件比值不该互相比较，也不该和完整应用比值比较。** 它们量的是不同的东西。
`provided` 的配准组件比值（约 1.29–1.34x）明显高于 `pcl_icp`（约 1.08–1.09x），
这一点与“`provided` 的成本集中在应用编译的模板路径、而 `pcl_icp` 的成本更多落在搜索和
编排上”一致，但当前没有 profile 或反汇编归属证据，所以这只能作为解释性假设。

## 4. 测试设计与执行

### 4.1 主机和 app-local Python 合同

    make -C test-rvv/e2e --no-print-directory test_python
    python3 -m unittest discover \
      -s test-rvv/e2e/apps/scan_odometry/tests/python -p 'test_*.py'

共享 suite 覆盖配置解析、部署准备与执行、JSONL 解析、业务 comparator、超时/退出传播和不覆盖合同。
app-local suite 覆盖 config 合同、manifest 与生成器、输出支持、输出合同、adapter 合同和
provided TSV。

### 4.2 QEMU correctness

两个 mode 各使用未存在的应用构建根：

```bash
make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry \
  EXPERIMENT=apps/scan_odometry/config/experiments/provided-standard.yaml \
  APP_BUILD_ROOT=<new-absolute-app-build-root>
make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry \
  EXPERIMENT=apps/scan_odometry/config/experiments/pcl-icp-standard.yaml \
  APP_BUILD_ROOT=<new-absolute-app-build-root>
```

每个 mode 只跑 3 个帧对，因为 experiment 声明了
`evidence.qemu_cases: [correct, dropout, planar-non-collinear]`，运行器只保留具有同名
`case_tags` 的帧。12 个帧对中，`provided` 取 `pair-000000`、`pair-000002`、`pair-000003`；
`pcl_icp` 取 `pair-000006`、`pair-000008`、`pair-000009`。

### 4.3 板卡 correctness

`board_run_fresh` 用新的 `APP_BUILD_ROOT` 与 `BOARD_COLLECTION_ID` 编译两侧、部署、逐帧执行
baseline/RVV，再由主机 adapter comparator 生成 `correctness-report.jsonl`。两个 mode 的 3 个
帧对 `execution_pass`、`parse_pass`、`correctness_pass` 全部为真，没有失败 gate。

这条证据证明当前应用身份在目标板卡上正确运行，并覆盖部署、抓回和比较链路；
它不提供任何性能信息。

### 4.4 与 benchmark 的关系

correctness 与 `board_benchmark` 运行的是同一批二进制和同一组参数文件，区别只在执行次数、
交替顺序和事后统计。正确性报告是 benchmark 的硬前置。差异清单见
[测试程序说明](../../../doc/test-programs.zh.md#4-correctness-与-benchmark-的区别)。

## 5. 结果分析

### 5.1 正确性结论

| 层 | `provided` | `pcl_icp` |
| --- | --- | --- |
| app-local Python 合同 | 通过 | 通过 |
| QEMU correctness | 3/3 | 3/3 |
| 板卡 correctness | 3/3 | 3/3 |

结论只覆盖当前应用身份、当前 3 个合成帧对和当前执行路径。`outlier`、`collinear`、
`coincident` 三个 case 不在当前 correctness 范围内（它们被 `qemu_cases` 过滤掉），
SemanticKITTI、其它点类型、其它 Scalar 和其它 layout 也不在范围内。

### 5.2 板卡测量

复用本轮已通过正确性的部署，每个 mode 每侧预热 3 次、每帧交替运行 10 对。

完整应用 `full_e2e_ms`：

| mode | 各帧中位数比值 | 配对范围 | 方向 |
| --- | --- | --- | --- |
| `provided` | 1.032x / 0.965x / 1.000x | 0.867–1.186x | 3/3 MIXED |
| `pcl_icp` | 1.003x / 1.037x / 1.028x | 0.940–1.080x | 3/3 MIXED |

组件中位数比值（baseline / RVV）：

| mode | `registration_total_ms` | `pcl_call_ms` |
| --- | --- | --- |
| `provided` | 1.29–1.34x | 1.24–1.29x |
| `pcl_icp` | 1.08–1.09x | 1.03–1.09x |

比值为 `median(baseline) / median(RVV)`，大于 1 表示该帧 RVV 较快。

**读法要点：**

- `pcl_icp` 三个帧的中位数都大于 1（1.003–1.037x），但配对范围仍跨过 1x，所以方向标为 MIXED。
  中位数大于 1 与“方向一致”是两回事，后者要求十对比值**全部**同向。
- 完整应用比值接近 1x，是因为 1.4 ms 左右的完整计时里，配准只占 0.07–0.26 ms，
  其余是输入解码、编排和序列化。
- 组件比值不是完整应用收益，也不能与 `full_e2e_ms` 相加：它们是对同一段时间的两种切分。
- 两个 mode 的组件比值不可互比，原因见第 3 节。

原始 `report.txt`、`summary.json` 与 JSONL 留在各次运行自己的
`log/board/<app_id>/<benchmark-id>/` 目录下，属于本地运行产物，不随发布树分发。

### 5.3 成本稀释假设

完整计时覆盖 PCD 文件读取与解码、TSV 解析、pipeline compute、位姿误差计算和 JSONL 序列化。
配准本身只占其中一小部分。当前没有 profile 或反汇编归属把时间差异定位到某个 RVV helper，
因此“局部向量化收益被输入输出和编排成本稀释”只能作为待验证假设。

本次输入每个点云只有 20 个点、每个帧对只有 16–20 条对应关系。这个规模本身会压低任何
逐点向量化的可见收益，也让固定开销主导计时。同样地，这需要 profile 证据才能确认。

### 5.4 结论边界

- 一轮 collection、每 mode 每帧 10 对、复跑预算 0、决策桶 `descriptive_only`；
- 只描述这 6 个合成帧对上的构建开关差异；
- 不能外推到真实扫描、其它点数、其它点类型、其它 layout、其它 row source 或其它硬件；
- 不能由 QEMU 或 correctness 结果推出任何性能结论；
- 不能由配准组件的差异推出完整应用加速，也不能反过来说 RVV 无效。

## 6. Traceability Map（可追踪性地图）

| 对象 | 层级 | 作用 | 证据角色 | 位置 |
| --- | --- | --- | --- | --- |
| main | application public entry | mode 解析、输入身份校验、序列化 | 应用入口合同 | [src/main.cpp](../src/main.cpp) |
| runProvided | provided pipeline | TSV 校验、协方差秩、一次 SVD、残差 | provided 完整边界 | [src/pipeline.cpp](../src/pipeline.cpp) |
| runPclIcp | pcl_icp pipeline | 搜索、迭代、收敛判据、累加位姿 | pcl_icp 完整边界 | [src/pipeline.cpp](../src/pipeline.cpp) |
| buildProvidedCorrespondences | correspondence | TSV 行失败关闭校验与 PCL 构造 | 输入合同 | [src/correspondence.cpp](../src/correspondence.cpp) |
| validateSearchCorrespondences | correspondence | 搜索结果失败关闭校验 | 搜索合同 | [src/correspondence.cpp](../src/correspondence.cpp) |
| runtime_adapter.py | shared ABI | 解析、身份转换、业务 comparator | 共享 ABI 合同 | [runtime_adapter.py](../runtime_adapter.py) |
| tests/python | app-local tests | config、manifest、生成器、输出合同 | correctness contract | [test_provided_tsv.py](../tests/python/test_provided_tsv.py) |
| qemu_smoke | QEMU runner | 两个 mode 各 3 帧 correctness | QEMU correctness only | [Makefile](../../../Makefile) |
| board_run_fresh | board runner | 编译、部署、执行、抓回、比较 | 板卡 correctness | [board.mk](../../../board.mk) |
| board_benchmark | board measurement | 预热 + 交替配对测量 | 一轮描述性测量 | [scripts/board_benchmark.py](../../../scripts/board_benchmark.py) |

## 7. 结论与后续工作

1. 两个 mode 的输入身份、对应关系、位姿估计和 JSONL 正确性合同由当前测试链验证。
2. QEMU 与目标板卡 comparator correctness 在两个 mode 上各 3/3 通过。
3. 一轮板卡配对测量的完整应用比值接近 1x 且每帧方向混合；不形成稳定加速结论，也不构成否定结论。
4. 配准组件比值在两个 mode 上都大于 1，但组件视图不等于完整应用收益，且两个 mode 不可互比。
5. 本报告不支持把 scan_odometry 写成 RVV 稳定加速示例。

后续工作：

- 需要 profile 或反汇编归属证据，才能把组件差异定位到具体 helper 并验证成本稀释假设；
- 若要把 `outlier`、`collinear`、`coincident` 纳入 correctness 范围，需扩展
  `evidence.qemu_cases` 并重新采集完整证据链；
- 真实数据结论需要先完成合法数据准备和独立验证，属于未来工作；
- 新的板卡运行必须使用新的应用构建根和 collection ID。

## 8. 复现命令与证据白名单

    make -C test-rvv/e2e --no-print-directory check_config
    make -C test-rvv/e2e --no-print-directory test_python
    make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry EXPERIMENT=apps/scan_odometry/config/experiments/provided-standard.yaml APP_BUILD_ROOT=<new-root>
    make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry EXPERIMENT=apps/scan_odometry/config/experiments/pcl-icp-standard.yaml APP_BUILD_ROOT=<new-root>
    make -C test-rvv/e2e --no-print-directory board_run_fresh APP_ID=scan_odometry BOARD_EXPERIMENT=apps/scan_odometry/config/experiments/provided-standard.yaml APP_BUILD_ROOT=<new-root> BOARD_COLLECTION_ID=<new-id>
    make -C test-rvv/e2e --no-print-directory board_run_fresh APP_ID=scan_odometry BOARD_EXPERIMENT=apps/scan_odometry/config/experiments/pcl-icp-standard.yaml APP_BUILD_ROOT=<new-root> BOARD_COLLECTION_ID=<new-id>
    make -C test-rvv/e2e --no-print-directory board_benchmark APP_ID=scan_odometry BOARD_DEPLOYMENT_ID=<passed-id>

build 目录、board output 和本机私有配置不属于文档证据入口；它们是被 git 忽略的本地运行产物。
