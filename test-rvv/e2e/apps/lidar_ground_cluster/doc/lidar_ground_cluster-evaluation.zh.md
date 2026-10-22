# LiDAR Ground Cluster：应用级 RVV 证据与复现实验报告

## 当前状态

当前共享应用标识为 `app_id=lidar_ground_cluster`。本轮使用新的应用构建目录，复用现有
baseline/RVV PCL install，完成三组证据：

| 证据 | 范围 | 结果 |
| --- | --- | --- |
| QEMU correctness | 合成 smoke 5 帧 | baseline/RVV comparator 5/5 通过 |
| 板卡 correctness | 同一 5 帧，新部署 | 执行、解析、业务比较全部通过 |
| 板卡配对测量 | 同一部署，每帧 10 对 | 完整应用中位数比值 1.001–1.013x，全部 MIXED |

QEMU summary 由本轮运行生成，记录 `evidence_role=qemu_correctness` 和两侧精确 binary 路径。
板卡报告位于 `log/board/<app_id>/<collection-id>/<collection-id>-correctness/`，
目录名由本次 `BOARD_COLLECTION_ID` 决定，属于被 git 忽略的本地运行产物，不随发布树分发。

结果 fingerprint/checksum、两层 build identity、deployment manifest replay 和文件 SHA 认证
不属于当前合同；输入 source SHA、严格 JSONL parser、GroundCluster 业务 comparator、
动态依赖/loader/SONAME 部署与失败传播仍保留。QEMU/板卡原正确性入口只提供 correctness。

因此：

    performance_conclusion_allowed = false
    decision_bucket = null

QEMU 与板卡 correctness 都不支持性能结论。板卡配对测量是一轮描述性数据，不能升级为稳定收益结论。
本文不构成 production doc-rvv 主题收尾，也不宣布 PCL RVV 路径在生产入口获得加速。

## 摘要

GroundCluster 是一个以 PointXYZI 点云为输入的地面分割与障碍物聚类应用。应用清理非有限点，执行 ROI
裁剪和 VoxelGrid 降采样，再使用固定参数的平面 RANSAC 估计并移除地面，最后通过 KdTree 和欧氏聚类生成
障碍物簇。当前输出保留源点身份、体素贡献、ground mask、cluster members、正确性结果和计时，
不包含结果 fingerprint/checksum。

三组证据都复用既有 PCL install，没有重建 PCL：

- QEMU correctness 在合成 smoke 5 帧上 5/5 通过，两侧 binary 均来自本轮新构建目录；
- 板卡 correctness 在同一 5 帧上完成 baseline/RVV 执行并通过主机 comparator；
- 板卡配对测量显示完整应用比值接近 1x 且每帧方向混合。

## 1. 背景与项目目的

### 1.1 应用背景

GroundCluster 将点云处理组织为一条可审计的应用流水线：输入适配、点云清理、空间裁剪、
体素降采样、地面模型估计、地面移除、障碍物聚类、规范化和 JSONL 序列化。应用同时保留
synthetic PCD adapter 与 SemanticKITTI adapter。真实 SemanticKITTI 属于未来工作；
仓库中的 SemanticKITTI 文件只用于 adapter 合同和一个人工小夹具，见
[数据源说明](../../../doc/data-sources.zh.md)。

### 1.2 当前证据范围

1. baseline/RVV 应用从显式 PCL install 编译到独立的新应用构建目录。
2. 合成 smoke 五帧输入完成 C++ 合同、QEMU correctness 和板卡 correctness。
3. 在同一批已通过正确性的部署上完成一轮有界板卡配对测量。
4. 区分“应用能正确运行”“采集完成”和“性能证据获得许可”这三个不同结论。

当前工作没有修改 PCL 生产源码，没有修改 GroundCluster 业务算法，也没有把诊断证据升级为
production adoption（生产采纳）。

## 2. 系统设计

### 2.1 输入、配置与输出合同

应用描述符位于 [app.yaml](../app.yaml)。它声明：

| 项目 | 当前定义 |
| --- | --- |
| 应用 ID | lidar_ground_cluster |
| 可执行文件 | lidar_ground_cluster |
| 数据 adapter | synthetic_pcd；SemanticKITTI adapter 已实现但真实数据未运行 |
| 点类型 | pcl::PointXYZI |
| 实验输入 | config/experiments/synthetic-smoke.yaml |
| PCL 模块 | 2d、common、features、filters、geometry、kdtree、ml、octree、sample_consensus、search、segmentation |

required_pcl_modules 是共享 module set 的闭包子集。应用链接命令只引用该声明闭包，
没有用无条件保留选项链接无关 PCL 库。

应用输出包含 pipeline status、结构化 error code、各阶段点数、plane coefficients、ground mask、
voxel provenance、cluster members 和 timing fields；结果 fingerprint/checksum 已删除。

### 2.2 处理流水线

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

实验配置冻结了 ROI [-20,20] x [-20,20] x [-3,8]、VoxelGrid leaf size 0.2、
plane/RANSAC、固定 seed policy pcl_fixed_12345、SAC 最大迭代次数 100、聚类容差 0.5、
聚类大小范围 [3,10000]。每一步都保留源点身份，因此 comparator 能验证结果点与输入点的对应关系。

### 2.3 当前构建与部署

baseline 和 RVV 使用相同 ISA、ABI、依赖根和 PCL module set。主要差异是：

- baseline：pcl_explicit_rvv=false；
- RVV：pcl_explicit_rvv=true。

`build_baseline/build_rvv` 从显式 baseline/RVV PCL install 编译应用，并要求新的应用侧构建目录。
部署从明确的本轮 binary 解析实际动态依赖，复制 runtime library、SONAME 名称和 loader；
不生成或重放 build/deployment identity manifest。

## 3. 实现说明

### 3.1 应用入口与参数合同

[src/main.cpp](../src/main.cpp) 负责参数白名单、数值解析、truth capability（真值能力）
解析、adapter 选择、pipeline 调用和 JSONL 序列化。当前正式 runner 只使用 correctness timing mode。

### 3.2 Pipeline 实现

[src/pipeline.cpp](../src/pipeline.cpp) 的 LidarPipeline::run 依次完成输入合同检查、
finite cleanup、ROI crop、PCL VoxelGrid、provenance reconstruction、PCL SAC plane segmentation、
ground mask、ground removal、PCL Euclidean cluster extraction、canonical sorting 和阶段计时。

### 3.3 正确性与身份保护

[tests/test_pipeline.cpp](../tests/test_pipeline.cpp) 覆盖输入点身份、truth capability、
adapter 文件合同、SemanticKITTI 小 fixture、Voxel provenance、重复坐标、稳定排序、固定
SAC seed、空输入、非法配置、JSONL timing boundary、truth projection、source IDs 和空子集
序列化。

## 4. 测试设计与执行

### 4.1 主机和 C++ 合同

    make -C test-rvv/e2e --no-print-directory check_config
    make -C test-rvv/e2e --no-print-directory test_python
    make -C test-rvv/e2e --no-print-directory test_cpp APP_ID=lidar_ground_cluster
    make -C test-rvv/e2e --no-print-directory check_release

test_python 验证应用/配置解析、board runner、JSONL/parser/comparator、退出码、collection ID、
失败传播和不覆盖发布。test_cpp 验证应用 C++ 合同并在 QEMU 环境运行测试二进制。

### 4.2 QEMU correctness

    summary: 本轮 qemu_smoke 生成，路径由 QEMU_SUMMARY 决定
    evidence_role: qemu_correctness
    frames: 5
    comparator: 5/5 通过
    PCL install: 复用现有 baseline/RVV install

本轮 binary 从新应用构建目录编译，summary 记录两侧精确 binary 路径。输出不含结果 fingerprint/checksum。
QEMU 只证明结果、日志结构和执行路径，不进入性能结论。

### 4.3 板卡 correctness

`board_run_fresh` 用新的 `APP_BUILD_ROOT` 与新的 `BOARD_COLLECTION_ID` 编译两侧、组装最小
runtime 树、部署到板卡、逐帧执行 baseline/RVV，再由主机 adapter comparator 生成
`correctness-report.jsonl`。本轮 5 帧的 `execution_pass`、`parse_pass`、`correctness_pass`
全部为真，没有失败 gate。

这条证据证明当前应用身份在目标板卡上正确运行，并覆盖部署、抓回和比较链路；
它不提供任何性能信息。

### 4.4 与 benchmark 的关系

correctness 与 `board_benchmark` 运行的是同一批二进制和同一组参数文件，区别只在执行次数、
交替顺序和事后统计。正确性报告是 benchmark 的硬前置：报告未全部通过时
`board_benchmark` 会直接拒绝运行。差异清单见
[测试程序说明](../../../doc/test-programs.zh.md#4-correctness-与-benchmark-的区别)。

## 5. 结果分析

### 5.1 正确性结论

| 层 | 范围 | 结果 |
| --- | --- | --- |
| Python/C++ 合同 | 共享 suite + GroundCluster C++ 测试 | 通过 |
| QEMU correctness | 合成 smoke 5 帧 | 5/5 通过 |
| 板卡 correctness | 同一 5 帧 | 5/5 通过 |

结论只覆盖当前应用身份、当前合成输入和当前执行路径。

### 5.2 板卡测量

复用本轮已通过正确性的部署，使用 `board_benchmark` 每侧预热 3 次、每帧交替运行 10 对。
结果：

| 指标 | 各帧中位数比值范围 | 方向 |
| --- | --- | --- |
| `full_e2e_ms`（完整应用） | 1.001–1.013x | 5/5 帧 MIXED |
| `compute_only_ms`（pipeline 计算） | 0.997–1.026x | 混合 |

比值为 `median(baseline) / median(RVV)`，大于 1 表示该帧 RVV 较快。每帧的十对比值范围都跨过 1x，
所以**当前没有稳定的端到端加速结论**，也不能反过来说 RVV 无效。

baseline 不是纯标量：两侧都开启 Eigen RVV 和编译器自动向量化，RVV 侧另外在 PCL 和应用编译中
定义 `__RVV10__`。因此这里量的是显式 RVV 构建开关的增量。

原始 `report.txt`、`summary.json` 与 JSONL 留在该次运行自己的
`log/board/<app_id>/<benchmark-id>/` 目录下，属于本地运行产物，不随发布树分发。

### 5.3 成本稀释假设

完整计时覆盖 adapter 文件读取、pipeline compute、规范化和序列化。pipeline 内部还包含
finite cleanup、ROI 筛选、VoxelGrid provenance、SAC/RANSAC、KdTree clustering、canonical
sorting 和 JSONL serialization。当前没有 profile 或 asm attribution 把时间差异定位到某一个
RVV helper，因此“局部向量化潜力被完整应用边界稀释”只能作为待验证假设，不能写成因果结论。

本次输入每帧只有约 220–320 个点，SAC 最大迭代 100 次、聚类规模上限 10000，主要成本落在
固定开销而非点数量级上。这个规模本身也会压低任何逐点向量化的可见收益。同样地，这也只是
假设，需要 profile 证据才能确认。

### 5.4 结论边界

- 一轮 collection、每帧 10 对、复跑预算 0、决策桶 `descriptive_only`；
- 只描述这 5 帧合成输入上的构建开关差异；
- 不能外推到其它点数、其它点类型、真实 SemanticKITTI、其它 row source、其它硬件或单独 PCL kernel；
- 不能由 QEMU 或 correctness 结果推出任何性能结论。

## 6. Traceability Map（可追踪性地图）

| 对象 | 层级 | 作用 | 证据角色 | 位置 |
| --- | --- | --- | --- | --- |
| main | application public entry | 参数、adapter、timing mode、序列化 | 应用入口合同 | [src/main.cpp](../src/main.cpp) |
| LidarPipeline::run | application pipeline | 清理、ROI、VoxelGrid、SAC、ground removal、clustering | 完整应用边界 | [src/pipeline.cpp](../src/pipeline.cpp) |
| PcdAdapter::load | input adapter | synthetic PCD/truth 合同 | 输入身份与 truth 合同 | [src/pcd_adapter.cpp](../src/pcd_adapter.cpp) |
| SemanticKittiAdapter::load | input adapter | SemanticKITTI 解码与 label 映射 | fixture correctness | [src/semantickitti_adapter.cpp](../src/semantickitti_adapter.cpp) |
| test_pipeline.cpp | C++ contract tests | 输入、truth、provenance、稳定性和序列化 | correctness/fallback contract | [tests/test_pipeline.cpp](../tests/test_pipeline.cpp) |
| qemu_smoke | QEMU runner | baseline/RVV 五帧 correctness | QEMU correctness only | [Makefile](../../../Makefile) |
| board_run_fresh | board runner | 编译、部署、执行、抓回、比较 | 板卡 correctness | [board.mk](../../../board.mk) |
| board_benchmark | board measurement | 预热 + 交替配对测量 | 一轮描述性测量 | [scripts/board_benchmark.py](../../../scripts/board_benchmark.py) |
| build_layers.py build-app | app build | 新目录编译应用 binary | 当前运行输入 | [scripts/build_layers.py](../../../scripts/build_layers.py) |
| generate_evidence_manifest.py prepare-deployment | deployment | 复制 binary、真实依赖与输入 | correctness 部署准备 | [scripts/generate_evidence_manifest.py](../../../scripts/generate_evidence_manifest.py) |

## 7. 结论与后续工作

1. 应用输入、pipeline、truth、provenance 和 JSONL 正确性合同由当前测试链验证。
2. QEMU 与目标板卡 comparator correctness 均为 5/5 通过。
3. 一轮板卡配对测量的完整应用比值接近 1x 且每帧方向混合；不形成稳定加速结论，也不构成否定结论。
4. 本报告不支持把 lidar_ground_cluster 写成 RVV 稳定加速示例。

后续工作：

- 需要 profile 或反汇编归属证据，才能把时间差异定位到具体 RVV helper，并验证成本稀释假设；
- 若要扩展规模，先用 `standard`（30 帧）或 `stress`（100 帧）合成档案，并重新采集完整证据链；
- 真实 SemanticKITTI 结论需要先完成合法数据准备和独立验证，属于未来工作；
- 新的板卡运行必须使用新的应用构建根和 collection ID。

## 8. 复现命令与证据白名单

主机合同与 QEMU/board correctness 命令见 [E2E README](../../../README.zh.md)。板卡 fresh run 使用新
`APP_BUILD_ROOT`，并复用现有 `PROFILE_BUILD_ROOT`；已存在应用侧 profile 目录会失败，不触发 PCL 重建。

    make -C test-rvv/e2e --no-print-directory check_config
    make -C test-rvv/e2e --no-print-directory test_python
    make -C test-rvv/e2e --no-print-directory test_cpp APP_ID=lidar_ground_cluster
    make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=lidar_ground_cluster APP_BUILD_ROOT=<new-root>
    make -C test-rvv/e2e --no-print-directory board_run_fresh APP_ID=lidar_ground_cluster APP_BUILD_ROOT=<new-root> BOARD_COLLECTION_ID=<new-id>
    make -C test-rvv/e2e --no-print-directory board_benchmark APP_ID=lidar_ground_cluster BOARD_DEPLOYMENT_ID=<passed-id>

build 目录、board output 和本机私有配置不属于文档证据入口；它们是被 git 忽略的本地运行产物。
